import argparse
import difflib
import hashlib
from functools import lru_cache
import json
import mimetypes
import os
import re
import subprocess
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from live_music import POLICY_VERSION, classify_event
from source_health import source_key
from fetch_krim_gf import process_krim_gf
from fetch_kassa24 import process_kassa24
from fetch_denys_karlov import process_denys_karlov
from fetch_sckii import process_sckii
from fetch_sevastopol_venues import process_sevastopol_venues

# Локально подхватываем ключи из .env. Уже заданные переменные
# окружения (например, GitHub Actions Secrets) не перезаписываются.
load_dotenv(override=False)

CHANNELS_FILE = "channels.json"
OUTPUT_FILE = "events.json"
EXCLUDED_VENUES_FILE = "excluded_venues.json"
EXCLUDED_ARTISTS_FILE = "excluded_artists.json"
DAYS_BACK = 2
# Точечная перепроверка старых анонсов не должна превращать обычный запуск
# парсера в полный обход архива. Проверяем только ограниченное число публичных
# Telegram-постов, а один и тот же пост — не чаще раза в сутки.
MAX_SOURCE_RECHECKS_PER_RUN = 20
SOURCE_RECHECK_INTERVAL = timedelta(hours=24)
SOURCE_RECHECK_TIMEOUT = 10
IMAGES_DIR = "images/events"
CACHE_DIR = ".cache"
BATCH_SIZE = 10  # max posts per Claude call
PERSIST_IMAGES = True

MOSCOW_TZ = ZoneInfo("Europe/Moscow")


def moscow_today(now: "datetime | None" = None) -> str:
    """Текущая календарная дата афиши в часовом поясе проекта."""
    return (now.astimezone(MOSCOW_TZ) if now else datetime.now(MOSCOW_TZ)).date().isoformat()

_CANCELLATION_MARKERS = (
    "отмен", "не состоится",
)


def _is_cancellation_text(text: str) -> bool:
    return any(marker in (text or "").lower() for marker in _CANCELLATION_MARKERS)


_EXPLICIT_CONCERT_DATE = re.compile(
    r"\b([0-3]?\d)\s+(января|февраля|марта|апреля|мая|июня|июля|августа|"
    r"сентября|октября|ноября|декабря)(?:\s+(20\d{2}))?\b", re.IGNORECASE,
)
_EXPLICIT_CONCERT_TIME = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
_MONTH_NUMBER = {name: month for month, name in enumerate(
    ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
     "августа", "сентября", "октября", "ноября", "декабря"), 1
)}

_SCHEDULE_LINE = re.compile(
    r"(?m)^\s*([0-3]?\d)\s+(января|февраля|марта|апреля|мая|июня|июля|августа|"
    r"сентября|октября|ноября|декабря)[ \t]*"
    r"(?:[|—–-]|,[ \t]*(?:понедельник|вторник|среда|четверг|пятница|суббота|воскресенье)[ \t]*,)"
    r"[ \t]*([01]?\d|2[0-3]):([0-5]\d)[ \t]*$",
    re.IGNORECASE,
)
_MUSIC_SCHEDULE_CUE = re.compile(
    r"концерт|трибьют|джаз|jazz|джем|пианист|музыкальн|piano|вокал|трио|группа|"
    r"\bрок[- ](?:поп|хит)|\bакустик[аеу]\b|живом звучании",
    re.IGNORECASE,
)
_KEYCAP_DIGIT = re.compile(r"([0-9])\ufe0f?\u20e3")
_WEEKDAY_HEADING = re.compile(
    r"(?im)^[ \t]*(понедельник|вторник|среда|четверг|пятница|суббота|воскресенье)[ \t]*$"
)
_WEEKDAY_NUMBER = {
    name: number for number, name in enumerate(
        ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
    )
}
_NUMERIC_SCHEDULE_DATE = re.compile(
    r"(?<!\d)([0-3]?\d)\s*[./]\s*([01]?\d)(?:\s*[./]\s*(20\d{2}))?(?!\d)"
)
_WEEKDAY_SCHEDULE_TIME = re.compile(
    r"\bначало\s+в\s*([01]?\d|2[0-3]):([0-5]\d)\b", re.IGNORECASE
)


def _weekday_schedule_slots(post: dict) -> dict[str, set[str]]:
    """Время каждой даты в расписании с группами по дням недели."""
    text = _KEYCAP_DIGIT.sub(r"\1", post.get("text") or "")
    if not re.search(r"расписание\s+концертов", text, re.IGNORECASE):
        return {}
    headings = list(_WEEKDAY_HEADING.finditer(text))
    if len(headings) < 2:
        return {}
    try:
        published = datetime.fromisoformat(post["date"]).astimezone(MOSCOW_TZ).date()
    except (KeyError, TypeError, ValueError):
        return {}

    slots: dict[str, set[str]] = {}
    for index, heading in enumerate(headings):
        body = text[heading.end():headings[index + 1].start() if index + 1 < len(headings) else len(text)]
        time_match = _WEEKDAY_SCHEDULE_TIME.search(body)
        if not time_match:
            continue
        announced_time = f"{int(time_match[1]):02d}:{time_match[2]}"
        for match in _NUMERIC_SCHEDULE_DATE.finditer(body[:time_match.start()]):
            try:
                announced = date(int(match[3]) if match[3] else published.year,
                                 int(match[2]), int(match[1]))
                if not match[3] and announced < published:
                    announced = announced.replace(year=published.year + 1)
            except ValueError:
                continue
            if (announced.weekday() == _WEEKDAY_NUMBER[heading[1].lower()]
                    and 0 <= (announced - published).days <= 60):
                slots.setdefault(announced.isoformat(), set()).add(announced_time)
    return slots


def _apply_weekday_schedule_times(post: dict, events: list[dict]) -> None:
    """Исправляет время, если исходное расписание даёт для даты один слот."""
    slots = _weekday_schedule_slots(post)
    for event in events:
        allowed = slots.get(event.get("date"))
        if allowed and len(allowed) == 1:
            event["time"] = next(iter(allowed))


def _schedule_music_sections(post: dict, today: str | None = None) -> list[dict]:
    """Явные музыкальные пункты датированной программы для проверки покрытия."""
    text = post.get("text") or ""
    if _is_cancellation_text(text):
        return []
    try:
        published = datetime.fromisoformat(post["date"]).astimezone(MOSCOW_TZ).date()
    except (KeyError, TypeError, ValueError):
        return []
    headings = list(_SCHEDULE_LINE.finditer(text))
    sections = []
    for index, heading in enumerate(headings):
        body = text[heading.start():headings[index + 1].start() if index + 1 < len(headings) else len(text)]
        if not _MUSIC_SCHEDULE_CUE.search(body):
            continue
        try:
            announced = date(published.year, _MONTH_NUMBER[heading[2].lower()], int(heading[1]))
            if announced < published:
                announced = announced.replace(year=published.year + 1)
        except ValueError:
            continue
        if 0 <= (announced - published).days <= 60 and announced.isoformat() >= (today or moscow_today()):
            sections.append({"date": announced.isoformat(),
                             "time": f"{int(heading[3]):02d}:{heading[4]}", "text": body.strip()})
    return sections


def _recover_schedule_events(post: dict, channel: dict, events: list[dict],
                             sections: list[dict], image_path: str) -> list[dict]:
    """Повторяет пропущенные пункты расписания по одному, без большого альбома."""
    result = list(events)
    for section in sections:
        matches = [event for event in result if event.get("date") == section["date"]]
        if len(matches) == 1 and not matches[0].get("time"):
            matches[0]["time"] = section["time"]
        if any(event.get("date") == section["date"] and event.get("time") == section["time"]
               for event in result):
            continue
        recovered = extract_events_single({**post, "text": section["text"]}, channel, image_path)
        recovered = [event for event in recovered if event.get("date") == section["date"]]
        for event in recovered:
            event["time"] = section["time"]
        if recovered:
            print(f"  Восстановлен пункт программы: {post.get('url')} {section['date']} {section['time']}")
            result.extend(recovered)
        else:
            print(f"  Не найден пункт программы: {post.get('url')} {section['date']} {section['time']}")
    return result


def _explicit_future_concert(post: dict, today: str | None = None) -> bool:
    """Узкий сигнал для повторной попытки: концерт с датой и временем."""
    text = post.get("text") or ""
    if _is_cancellation_text(text) or not re.search(r"\b(?:концерт|трибьют)\b", text, re.IGNORECASE):
        return False
    match = _EXPLICIT_CONCERT_DATE.search(text)
    if not match or not _EXPLICIT_CONCERT_TIME.search(text):
        return False
    try:
        published = datetime.fromisoformat(post["date"]).astimezone(MOSCOW_TZ).date()
        year = int(match[3]) if match[3] else published.year
        announced = date(year, _MONTH_NUMBER[match[2].lower()], int(match[1]))
        if not match[3] and announced < published:
            announced = announced.replace(year=year + 1)
    except (KeyError, TypeError, ValueError):
        return False
    return (0 <= (announced - published).days <= 60
            and announced.isoformat() >= (today or moscow_today()))


def download_image(url: str):
    """Скачивает картинку локально, возвращает путь вида /images/events/<hash>.<ext>."""
    if not url:
        return None
    if not PERSIST_IMAGES:
        return url
    os.makedirs(IMAGES_DIR, exist_ok=True)
    url_hash = hashlib.md5(url.encode()).hexdigest()
    # Пробуем определить расширение из URL
    ext = "jpg"
    path_part = url.split("?")[0].split("/")[-1]
    if "." in path_part:
        guessed = path_part.rsplit(".", 1)[-1].lower()
        if guessed in ("jpg", "jpeg", "png", "webp", "gif"):
            ext = guessed
    local_path = os.path.join(IMAGES_DIR, f"{url_hash}.{ext}")
    if os.path.exists(local_path):
        return f"/{local_path}"
    try:
        resp = httpx.get(url, timeout=15, follow_redirects=True,
                         headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        # Уточняем расширение по Content-Type если не определили из URL
        ct = resp.headers.get("content-type", "")
        guessed_ext = mimetypes.guess_extension(ct.split(";")[0].strip())
        if guessed_ext and guessed_ext.lstrip(".") in ("jpg", "jpeg", "png", "webp", "gif"):
            ext = guessed_ext.lstrip(".")
            local_path = os.path.join(IMAGES_DIR, f"{url_hash}.{ext}")
        with open(local_path, "wb") as f:
            f.write(resp.content)
        return f"/{local_path}"
    except Exception:
        # Внешние URL Telegram часто одноразовые или недоступны из браузера
        # посетителя. Карточка без постера лучше, чем ссылка, из-за которой
        # целиком срывается публикация готовой афиши.
        return None


def _cache_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _cache_read(text: str, *, llm: bool = True):
    filename = f"{_cache_key(text)}.json"
    root = Path(CACHE_DIR)
    # Старые ответы лежали в корне вместе с локальным OCR и отчётами.
    for directory in ((root / "llm", root) if llm else (root,)):
        try:
            return json.loads((directory / filename).read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
    return None


def _cache_write(text: str, data, *, llm: bool = True):
    directory = Path(CACHE_DIR) / "llm" if llm else Path(CACHE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{_cache_key(text)}.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def load_channels():
    with open(CHANNELS_FILE, encoding="utf-8") as f:
        data = json.load(f)
    groups = (
        data["channels"],
        data.get("max_channels", []),
        data.get("vk_channels", []),
        data.get("instagram_channels", []),
    )
    # Сверяем города каналов со справочником cities.json — предупреждаем о незнакомых.
    unknown = sorted({
        ch["city"] for group in groups for ch in group
        if ch.get("city") and _canon_city(ch["city"]) is None
    })
    if unknown:
        print(f"⚠️  Города каналов вне справочника cities.json: {', '.join(unknown)}")
    return groups


# Защита от неполного или зацикленного листинга при изменении разметки.
_MAX_TELEGRAM_FEED_PAGES = 64
_TELEGRAM_FEED_HANDLE = re.compile(r"[A-Za-z0-9_]{3,}")
_TELEGRAM_FEED_CURSOR = re.compile(r"before=([1-9][0-9]{0,15})")


def _telegram_before(anchor, base_url: str):
    try:
        parts = urlsplit(urljoin(base_url, anchor.get("href", "")))
    except ValueError:
        return None
    own_path = urlsplit(base_url).path.casefold()
    if (parts.scheme != "https" or parts.netloc.casefold() != "t.me"
            or parts.path.rstrip("/").casefold() != own_path or parts.fragment):
        return None
    match = _TELEGRAM_FEED_CURSOR.fullmatch(parts.query)
    if not match or anchor.get("data-before", match[1]) != match[1]:
        return None
    return int(match[1])


def fetch_posts(username: str, days_back: int) -> list[dict]:
    """Читает все доступные страницы публичной ленты в заданном окне."""
    if not _TELEGRAM_FEED_HANDLE.fullmatch(username):
        raise ValueError(f"некорректное имя Telegram-канала {username!r}")
    base_url = f"https://t.me/s/{username}"
    headers = {"User-Agent": "Mozilla/5.0"}
    cutoff = datetime.now(timezone.utc) - timedelta(days=days_back)
    posts = {}
    before = None

    for _ in range(_MAX_TELEGRAM_FEED_PAGES):
        url = f"{base_url}?before={before}" if before is not None else base_url
        response = httpx.get(url, headers=headers, follow_redirects=before is None, timeout=15)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        newest_on_page = None

        for msg in soup.select(".tgme_widget_message[data-post]"):
            data_post = msg["data-post"]
            handle, _, raw_id = data_post.partition("/")
            if handle.casefold() != username.casefold() or not re.fullmatch(r"[1-9][0-9]{0,15}", raw_id):
                continue
            post_id = int(raw_id)
            # У видео дата находится внутри отдельного блока ссылки на пост.
            time_tag = msg.select_one(".tgme_widget_message_date time[datetime]") or msg.select_one("time[datetime]")
            if not time_tag:
                continue
            try:
                post_dt = datetime.fromisoformat(time_tag["datetime"])
            except (TypeError, ValueError):
                continue
            if post_dt.tzinfo is None:
                continue
            if newest_on_page is None or post_dt > newest_on_page:
                newest_on_page = post_dt
            if post_dt < cutoff:
                continue
            text_tag = msg.select_one(".tgme_widget_message_text")
            text = text_tag.get_text(separator="\n").strip() if text_tag else ""
            image_urls = []
            thumbnail_url = None

            # Извлекаем ВСЕ картинки из поста (альбомы/карусели)
            for image_tag in msg.select(".tgme_widget_message_photo_wrap"):
                if image_tag and image_tag.get("style"):
                    style = image_tag["style"]
                    if "url(" in style:
                        img_url = style.split("url('")[-1].split("')")[0]
                        if img_url and img_url not in image_urls:
                            image_urls.append(img_url)

            video_tag = msg.select_one(".tgme_widget_message_video_thumb")
            if video_tag and video_tag.get("style"):
                style = video_tag["style"]
                if "url(" in style:
                    thumbnail_url = style.split("url('")[-1].split("')")[0]

            post_url = f"https://t.me/{data_post}"
            if post_id in posts:
                # Страницы могут пересечь один альбом. Не теряем подпись и фото.
                post = posts[post_id]
                image_urls = list(dict.fromkeys([*(post["images"] or []), *image_urls]))
                text = post["text"] or text
                thumbnail_url = post["thumbnail"] or thumbnail_url
                post_url = post["url"]
            posts[post_id] = {
                "date": post_dt.isoformat(),
                "text": text,
                "image": image_urls[0] if image_urls else None,
                "images": image_urls,
                "thumbnail": thumbnail_url,
                "url": post_url,
            }

        # Закреплённое старое сообщение само по себе не означает конец окна.
        if newest_on_page is not None and newest_on_page < cutoff:
            break
        next_page = soup.select_one("a.tme_messages_more[data-before], a.tme_messages_more[href*='?before=']")
        if next_page is None:
            break
        cursor = _telegram_before(next_page, base_url)
        if cursor is None or (before is not None and cursor >= before):
            raise ValueError(f"{username}: некорректная ссылка на старые посты Telegram")
        before = cursor
    else:
        raise ValueError(f"{username}: достигнут лимит {_MAX_TELEGRAM_FEED_PAGES} страниц Telegram")

    result = []
    for _, post in sorted(posts.items()):
        images = post["images"]
        if not post["text"] and len(images) != 1:
            continue
        post["images"] = images if len(images) > 1 else None
        result.append(post)
    return result


_TELEGRAM_POST_URL_RE = re.compile(r"^https://t\.me/([A-Za-z0-9_]{3,})/(\d+)(?:[/?#].*)?$")


def fetch_telegram_post(source_url: str):
    """Получает один публичный Telegram-пост без ограничения по дате.

    URL строго валидируется: точечная сверка никогда не ходит по произвольным
    ссылкам из архива. Отсутствующий/удалённый пост и сетевая ошибка не меняют
    карточку — это отличается от явной отметки об отмене в доступном посте.
    """
    match = _TELEGRAM_POST_URL_RE.fullmatch(source_url or "")
    if not match:
        return None
    username, post_id = match.groups()
    try:
        response = httpx.get(
            source_url, headers={"User-Agent": "Mozilla/5.0"},
            follow_redirects=True, timeout=SOURCE_RECHECK_TIMEOUT,
        )
        response.raise_for_status()
    except Exception as exc:
        print(f"  Не удалось перепроверить {source_url}: {exc}")
        return None

    soup = BeautifulSoup(response.text, "html.parser")
    expected_data_post = f"{username}/{post_id}"
    message = next((item for item in soup.select(".tgme_widget_message")
                    if item.get("data-post") == expected_data_post), None)
    if message is None:
        # Страница могла отдать заглушку, чужой пост или удалённый контент.
        # Ничего не скрываем по одному этому признаку.
        return None
    time_tag = (message.select_one(".tgme_widget_message_date time[datetime]")
                or message.select_one("time[datetime]"))
    text_tag = message.select_one(".tgme_widget_message_text")
    if not time_tag:
        return None
    try:
        post_date = datetime.fromisoformat(time_tag["datetime"])
    except (KeyError, ValueError):
        return None

    images = []
    for image_tag in message.select(".tgme_widget_message_photo_wrap"):
        style = image_tag.get("style", "")
        if "url(" in style:
            image_url = style.split("url('")[-1].split("')")[0]
            if image_url and image_url not in images:
                images.append(image_url)
    text = text_tag.get_text(separator="\n").strip() if text_tag else ""
    if not text and len(images) != 1:
        return None
    return {
        "date": post_date.isoformat(),
        "text": text,
        "image": images[0] if images else None,
        "images": images if len(images) > 1 else None,
        "url": source_url,
    }


# --- LLM (OpenAI-совместимый API, по умолчанию Yandex AI Studio) ---

_SYSTEM_PROMPT = """Ты анализируешь посты из Telegram-канала крымского заведения.
Извлекай музыкальные мероприятия из текста поста.

Отбирай только ОЧНЫЕ ЖИВЫЕ МУЗЫКАЛЬНЫЕ ВЫСТУПЛЕНИЯ для слушателей.
Не извлекай женские/мужские круги, интуитивные танцы, ecstatic dance,
звукотерапевтические сеансы, ритуалы, DJ-интенсивы, обычное караоке гостей,
DJ/виниловые сеты без живого исполнения, музыкальные игры и фоновые плейлисты.
Ведущий игры, DJ и преподаватель не становятся концертными исполнителями
из-за наличия имени. Слова «концерт» или «живая музыка» сами по себе не
превращают квиз, практику или гастроужин в музыкальное выступление.
Не выдумывай концертный блок. Из смешанной программы выделяй именно
самостоятельное музыкальное выступление; не смешивай разные дни афиши.
Сохраняй настоящие концерты с караоке после, живой вокал под минус,
караоке с живым оркестром, концерты с дегустацией и инструментальные
медитативные концерты. Не запрещай жанры и инструменты.
Поле source_excerpt: короткая ТОЧНАЯ цитата из текущего поста о программе
ИМЕННО ЭТОГО события (не соседней даты), или null. В description сохраняй
основной формат и роль музыкантов, а не только рекламные эпитеты.

ГЛАВНОЕ ПРАВИЛО: если в посте НЕТ музыкального мероприятия — верни пустой массив [].
НЕ создавай объект-заглушку с пустыми полями и пояснением в description.
НЕ пиши в description фразы вида «нет мероприятий», «не содержит анонса», «информации о мероприятии нет» —
такие описания запрещены, это значит, что события нет, и нужно вернуть [].

НЕ включай в результат:
- мастер-классы, интенсивы, курсы, обучение, танцевальные классы;
- «дни свободного творчества», открытые микрофоны без конкретных исполнителей;
- выставки, кинопоказы, лекции, ярмарки, встречи с режиссёрами о кино (если нет живой музыки);
- общие анонсы без конкретного исполнителя/группы на конкретную дату;
- экскурсии, музеи, прогулки, спортивные забеги, вечеринки без музыки, рекламу отеля;
- музыкальное лото, музлото, музыкальные квизы и игры с угадыванием хитов;
- рассказы путешественников, новости заведения без анонса события.

ВАЖНО: правило для поля date.
- В каждом запросе указана дата публикации поста. Ориентируйся на неё, а не на свои знания.
- Если год события в тексте не указан — это анонс: бери год из даты публикации; если полученная дата оказывается раньше даты публикации — бери следующий год.
- Никогда не ставь год раньше года публикации поста.

ВАЖНО: поле artist должно быть заполнено всегда.
- Если в тексте назван конкретный исполнитель/группа — используй его.
- Если исполнитель не назван, но из текста понятно что за событие — придумай короткое название-описание (1-4 слова), например: «Живая музыка», «Джазовый вечер», «Акустический концерт», «Кавер-вечер», «Вечер романса», «Фолк-концерт» и т.п.
- НЕ оставляй artist: null — всегда генерируй осмысленное название из контекста.
- Если для события невозможно придумать осмысленное название артиста — события НЕТ, верни [].

Поля события:
- date: "YYYY-MM-DD" или null
- time: "HH:MM" или null
- artist: название группы/исполнителя или null
- event_type: "концерт" / "джем" / "трибьют" / "вечеринка" / "фестиваль" / "другое"
- venue: конкретное место проведения или null
- city: фактический город проведения, в том числе вне Крыма, или null. Не подменяй город проведения городом канала или родным городом исполнителя.
- price: цена, "бесплатно" или null
- description: 1-2 предложения"""


def _call_llm(prompt: str, max_retries: int = 2) -> str:
    """Вызывает OpenAI-совместимый LLM API (по умолчанию Yandex AI Studio).

    Настройки через env:
      LLM_API_URL   — endpoint /v1/chat/completions (дефолт: Yandex AI Studio)
      LLM_API_KEY   — API-ключ (Yandex: Authorization: Api-Key <key>)
      LLM_MODEL     — id модели (Yandex: gpt://<folder>/yandexgpt-lite/latest)
    Возвращает текст ответа или пустую строку при ошибке.
    """
    api_key = os.environ.get("LLM_API_KEY", os.environ.get("DEEPSEEK_API_KEY", ""))
    if not api_key:
        print(" [LLM_API_KEY не задан]", end="")
        return ""

    api_url = os.environ.get("LLM_API_URL", "https://ai.api.cloud.yandex.net/v1/chat/completions")
    model = os.environ.get("LLM_MODEL", "")
    if not model:
        folder = os.environ.get("YANDEX_FOLDER_ID", "")
        model = f"gpt://{folder}/yandexgpt-lite/latest" if folder else "yandexgpt-lite/latest"

    headers = {
        "Authorization": f"Api-Key {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 2048,
    }

    for attempt in range(max_retries + 1):
        try:
            resp = httpx.post(api_url, headers=headers, json=payload, timeout=120)
            resp.raise_for_status()
            data = resp.json()
            return (data["choices"][0]["message"]["content"] or "").strip()
        except httpx.TimeoutException:
            if attempt < max_retries:
                time.sleep(2 ** (attempt + 1))
                continue
            print(" [llm timeout]", end="")
            return ""
        except httpx.HTTPStatusError as e:
            print(f" [llm error: {e.response.status_code} {e.response.text[:200]}]", end="")
            if attempt < max_retries:
                time.sleep(2 ** (attempt + 1))
                continue
            return ""
        except Exception as e:
            print(f" [llm exception: {e}]", end="")
            return ""
    return ""


def _parse_claude_json(raw: str):
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


_PLACEHOLDER_TITLES = {
    "", "не указано", "не указан", "неизвестно", "без названия",
    "null", "none", "undefined", "nan",
}


def is_placeholder_title(value) -> bool:
    return " ".join(str(value or "").casefold().split()) in _PLACEHOLDER_TITLES


_SCALAR_FIELDS = (
    "artist", "venue", "event_type", "genre", "price", "description",
    "date", "time", "source_channel", "source_city",
)


def _to_scalar(value):
    """Приводит значение поля к строке, если LLM вернул список/число."""
    if isinstance(value, str):
        if value.strip().lower() in ("null", "none", "undefined", "nan"):
            return None
        return value
    if isinstance(value, list):
        return ", ".join(str(v) for v in value if v not in (None, "") and str(v).lower() not in ("null", "none"))
    if value is None:
        return None
    return str(value)


def _valid_date_or_none(value):
    """Возвращает строгую календарную дату YYYY-MM-DD или None.

    LLM иногда возвращает шаблоны вроде 2026-08-XX или
    несуществующие дни. Такие значения не должны участвовать
    в сортировке, ID и датированной дедупликации.
    """
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _sanitize_event_dates(events: list[dict]) -> int:
    """Очищает невалидные даты; возвращает число исправлений."""
    cleaned = 0
    for event in events:
        raw = event.get("date")
        if not raw:
            continue
        valid = _valid_date_or_none(raw)
        if valid is None:
            event["date"] = None
            cleaned += 1
        else:
            event["date"] = valid
    return cleaned


def _valid_time_or_none(value):
    """Нормализует HH:MM и понятный диапазон HH:MM–HH:MM."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    labelled_start = re.search(r"(\d{1,2}:\d{2})\s*\((?:начало|старт)[^)]*\)", value, re.IGNORECASE)
    if labelled_start:
        return _valid_time_or_none(labelled_start.group(1))
    match = re.fullmatch(r"(\d{1,2}):(\d{2})(?:\s*[-–—]\s*(\d{1,2}):(\d{2}))?", value)
    if not match:
        return None

    def canonical(hour: str, minute: str):
        h, m = int(hour), int(minute)
        if not (0 <= h <= 23 and 0 <= m <= 59):
            return None
        return f"{h:02d}:{m:02d}"

    start = canonical(match.group(1), match.group(2))
    if start is None:
        return None
    if match.group(3) is None:
        return start
    end = canonical(match.group(3), match.group(4))
    return f"{start}–{end}" if end is not None else None


def _sanitize_event_times(events: list[dict]) -> tuple[int, int]:
    """Возвращает (нормализовано, очищено)."""
    normalized = cleaned = 0
    for event in events:
        raw = event.get("time")
        if not raw:
            continue
        valid = _valid_time_or_none(raw)
        if valid is None:
            event["time"] = None
            cleaned += 1
        elif valid != raw:
            event["time"] = valid
            normalized += 1
    return normalized, cleaned


_REFUSAL_MARKERS = (
    "нет музыкальных", "нет музыкального", "нет мероприятий", "не содержит анонса",
    "не содержит музыкальных", "информации о музыкальном мероприятии нет",
    "не является музыкальным", "не анонсирует", "без музыкального сопровождения",
    "нет информации о музыкальном", "музыкальных мероприятий не",
    "без конкретного музыкального",
)

# Не-музыкальные форматы, которые yandexgpt-lite упорно извлекает как события,
# несмотря на запрет в системном промпте: кино, забеги, экскурсии, премьеры.
_NON_MUSIC_MARKERS = (
    "кино под открытым небом", "кинопоказ", "кино на стене",
    "показ фильма", "ночь кино", "премьера драмеди", "премьера фильма",
    "арт-забег", "утренний забег",
    "групповая экскурсия", "спортивный забег", "велоэкскурсия", "пешая экскурсия",
    "кинолекторий", "stand-up", "standup", "стендап", "музлото",
)


def _is_refusal_event(e: dict) -> bool:
    """True, если LLM вернул объект-заглушку вместо []: в description он сам
    признался, что мероприятия нет. Такие события отбрасываем всегда."""
    desc = (e.get("description") or "").lower()
    if any(m in desc for m in _REFUSAL_MARKERS):
        return True
    if any(m in desc for m in _NON_MUSIC_MARKERS):
        return True
    # Встречи о кино могут прийти как «другое», без имени в artist.
    cinema_meeting = "встреч" in desc and any(word in desc for word in (
        "режисс", "киноиндустр", "вопросы о кино", "сценарист",
    ))
    live_music = any(word in desc for word in ("концерт", "живой музык", "живая музыка", "выступление группы", "джем"))
    if cinema_meeting and not live_music:
        return True
    artist = _normalize(e.get("artist") or "")
    event_type = _normalize(e.get("event_type") or "")
    non_music_prefixes = (
        "экскурсия", "лекция", "мастер класс", "кинопоказ", "выставка",
        "standup", "стендап", "музлото",
    )
    if artist.startswith(non_music_prefixes) or event_type in non_music_prefixes:
        return True
    # Пустая заглушка: нет ни описания, ни артиста, ни площадки, ни даты
    if not desc and not e.get("artist") and not e.get("venue") and not e.get("date") and not e.get("time"):
        return True
    return False


def _only_event_dicts(events) -> list[dict]:
    """Отбрасывает элементы массива, которые не являются словарями событий.
    LLM изредка возвращает вместо объекта строку (например «нет событий»)."""
    cleaned = []
    for e in events:
        if not isinstance(e, dict):
            continue
        for field in _SCALAR_FIELDS:
            if field in e:
                e[field] = _to_scalar(e[field])
        if _is_refusal_event(e):
            continue
        cleaned.append(e)
    return cleaned


def _clean_batch_result(result: dict) -> dict:
    """Чистит результат батча: значение каждого url — массив словарей событий."""
    cleaned = {}
    for url, events in result.items():
        if isinstance(events, list):
            cleaned[url] = _only_event_dicts(events)
    return cleaned


def _post_date_str(post: dict) -> str:
    """Дата публикации поста в формате YYYY-MM-DD (для промпта и кэш-ключа)."""
    return (post.get("date") or "")[:10]


# Исправляем только известные ошибки конкретного анонса до дедупликации.
# На Ленина, 8 есть и другой клуб. Адрес не является глобальным псевдонимом.
_SOURCE_CORRECTIONS = {
    "https://t.me/afisha_crimea/9243": {
        "venue": {"ДК «Корабель»": "ДК «Корабел»"},
        "source_city": {"Крым": "Керчь"},
        "time": {None: "15:00"},
    },
    "https://vk.com/wall-233167471_1150": {
        "date": {"2027-12-31": "2026-12-31"},  # «Встречаем 2027-й»
        "venue": {"г. Севастополь, ул. Ленина, 8": "Ресторан «У Чёрного моря»"},
    },
}


def apply_source_corrections(event: dict) -> None:
    if (event.get("source_url") == "https://vk.com/wall-233167471_1273"
            and "хайпетри" in _normalize(event.get("artist") or "").replace(" ", "")):
        event.update(date="2027-01-02", time="21:00")
    if (event.get("source_url") == "https://t.me/rocknroll_92/7052"
            and event.get("date") == "2026-08-07"):
        event.update(artist="Максим Шеремет", venue="Рок-н-рольщики (Севастополь)",
                     source_city="Севастополь")
    if (event.get("source_url") == "https://t.me/rocknroll_92/8048"
            and event.get("date") == "2026-12-13" and "домино" in (event.get("artist") or "").lower()):
        event.update(date="2026-12-12", time="21:00")
    if (event.get("source_url") == "https://t.me/sevastopol_jazz/1346"
            and event.get("date") == "2026-12-25"
            and "шакель" in (event.get("artist") or "").casefold()
            and "ирей" in (event.get("venue") or "").casefold()):
        event["source_city"] = "Симферополь"
        if not event.get("time"):
            event["time"] = "19:30"
        if not event.get("price"):
            event["price"] = "от 1 000 ₽"
    for field, replacements in _SOURCE_CORRECTIONS.get(event.get("source_url"), {}).items():
        value = event.get(field)
        if (value is None or isinstance(value, str)) and value in replacements:
            event[field] = replacements[value]
    if (event.get("source_url") == "https://vk.com/wall-233167471_1150"
            and event.get("date") == "2026-12-31" and not event.get("time")):
        event["time"] = "22:00"  # Уточнение в объявлении wall-233167471_1218.



def fix_event_year(event: dict, post_date_iso: str) -> None:
    """Страховка от неверно угаданного года: анонс не может быть сильно раньше поста.

    Если дата события отстаёт от даты публикации больше чем на 60 дней —
    год угадан неверно; подставляем год публикации (или следующий).
    Небольшое отставание не трогаем: пост о только что прошедшем событии
    отфильтруется дальше как прошедший.
    """
    d = event.get("date")
    if not d or not post_date_iso:
        return
    try:
        ev = date.fromisoformat(str(d)[:10])
        pd = date.fromisoformat(post_date_iso[:10])
    except ValueError:
        return
    if (pd - ev).days <= 60:
        return
    for year in (pd.year, pd.year + 1):
        try:
            cand = ev.replace(year=year)
        except ValueError:  # 29 февраля в невисокосном году
            cand = date(year, 2, 28)
        if (pd - cand).days <= 60:
            event["date"] = cand.isoformat()
            return


def extract_events_single(post: dict, channel_meta: dict, image_path: str) -> list[dict]:
    """Извлекает события из одного поста, учитывая изменения его текста и афиши."""
    text = post["text"]
    post_date = _post_date_str(post)
    cache_key = json.dumps(["single-v2", post.get("url"), post_date, text,
                            post.get("_poster_hash", image_path), channel_meta["title"], channel_meta["city"]])
    cached = _cache_read(cache_key)
    if cached is not None:
        return cached

    user_text = f"""Заведение: {channel_meta['title']}, город: {channel_meta['city']}.
Дата публикации поста: {post_date}.

Текст поста:
\"\"\"
{text}
\"\"\"

Если пост содержит расписание/афишу на несколько дней — извлеки отдельное мероприятие на каждую дату ТОЛЬКО если для неё указан конкретный исполнитель/группа или другие детали (время, цена).
Если по дням нет конкретных деталей — верни [].

Не переноси название, дату, площадку, цену, описание или постер из другого
поста в батче. Каждое поле события должно быть явно подтверждено ТЕКУЩИМ
постом. Город сам по себе не является площадкой: если конкретное место не
названо, верни venue: null.

Верни JSON-массив событий. Если мероприятий нет — верни [].
Верни только JSON, без пояснений."""

    raw = _call_llm(user_text)
    result = _parse_claude_json(raw)
    if not isinstance(result, list):
        return []
    result = _only_event_dicts(result)
    _cache_write(cache_key, result)
    return result


def extract_events_multi(post: dict, channel_meta: dict, image_paths: list[str]) -> list[dict]:
    """Извлекает события из текста поста с несколькими картинками.

    Картинки в этот LLM-запрос не передаются, поэтому модель не должна
    угадывать их соответствие событиям. Безопасное назначение выполняется
    отдельно в ``_assign_event_images``.
    """
    text = post["text"]
    post_date = _post_date_str(post)
    print(f"\n  [multi] {post.get('url', '?')} {len(image_paths)} images", end="")
    cache_key = hashlib.sha256(("multi-v2:" + post_date + ":" + text + ":" + ",".join(image_paths)).encode("utf-8")).hexdigest()[:16]
    print(f" key={cache_key}", end="")
    cached = _cache_read(cache_key)
    print(f" cache={cached is not None}", end="")
    if cached is not None:
        return _only_event_dicts(cached)

    user_text = f"""Заведение: {channel_meta['title']}, город: {channel_meta['city']}.
Дата публикации поста: {post_date}.

Текст поста:
\"\"\"
{text}
\"\"\"

К посту приложено {len(image_paths)} изображений, но ты их не видишь.
Не добавляй image_index или image_indices и не пытайся сопоставлять картинки.

Верни JSON-массив событий. Если мероприятий нет — верни [].
Верни только JSON, без пояснений."""

    raw = _call_llm(user_text)
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    print(f" [raw: {raw[:100]}]", end="")

    try:
        events = json.loads(raw)
    except json.JSONDecodeError:
        print(" [parse error]")
        return []
    if not isinstance(events, list):
        return []
    events = _only_event_dicts(events)
    print(f" -> {len(events)} events", end="")
    _cache_write(cache_key, events)
    return events


def extract_events_batch(posts: list[dict], channel_meta: dict) -> dict[str, list[dict]]:
    """Извлекает события из батча постов одним вызовом DeepSeek.
    Возвращает dict: post_url -> [events...].
    """
    if not posts:
        return {}

    cache_texts = [json.dumps(["batch-v2", p.get("url"), _post_date_str(p), p["text"]]) for p in posts]
    cached = _cache_read("\n---\n".join(cache_texts))
    if cached is not None:
        print(f" [кэш]", end="")
        return _clean_batch_result(cached)

    posts_section = ""
    for i, post in enumerate(posts):
        url = post.get("url") or f"post_{i}"
        posts_section += f"\n--- POST {i+1} (url: {url}, дата публикации: {_post_date_str(post)}) ---\n{post['text']}\n"

    user_text = f"""Заведение: {channel_meta['title']}, город: {channel_meta['city']}.

{posts_section}

Для КАЖДОГО поста извлеки музыкальные мероприятия. Верни JSON-объект где ключи — url поста (точно как указано выше), а значения — массивы событий.

Если пост содержит расписание/афишу на несколько дней — извлеки отдельное мероприятие на каждую дату ТОЛЬКО если для неё указан конкретный исполнитель/группа или другие детали (время, цена).
Если по дням нет конкретных деталей — верни пустой массив [].

Не переноси название, дату, площадку, цену, описание или постер между POST.
Каждое поле события должно быть явно подтверждено именно тем POST, в ключе
которого оно возвращается. Город не является площадкой: если место не
названо, возвращай venue: null.

Если мероприятий нет ни в одном посте — верни {{}}.
Верни только JSON, без пояснений."""

    raw = _call_llm(user_text)
    result = _parse_claude_json(raw)
    if not isinstance(result, dict):
        return {}
    result = _clean_batch_result(result)
    _cache_write("\n---\n".join(cache_texts), result)
    return result


def fetch_max_posts(chat_id: int, token: str, days_back: int) -> list[dict]:
    from fetch_max import fetch_max_posts as _fetch
    return _fetch(chat_id, token, days_back)


def fetch_vk_posts(domain: str, token: str, days_back: int) -> list[dict]:
    from fetch_vk import fetch_vk_posts as _fetch
    return _fetch(domain, token, days_back)


def fetch_instagram_posts_wrapper(username: str, days_back: int) -> list[dict]:
    from fetch_instagram import fetch_instagram_posts as _fetch
    return _fetch(username, days_back)


def process_yandex_afisha(all_events: list, source_stats: dict = None, source_updates: dict = None):
    from fetch_yandex_afisha import fetch_all_crimea, CITIES
    print("\nЯндекс.Афиша — крымские города...")
    posts = fetch_all_crimea()
    fetched_at = datetime.now(timezone.utc).isoformat()
    count = 0
    for post in posts:
        pre = post["_prefilled"]
        if source_updates is not None:
            source_updates[pre["source_url"]] = {"cancelled": _is_cancellation_text(post.get("text", ""))}
        event = {
            "date": pre["date"],
            "time": pre["time"],
            "artist": pre["artist"],
            "venue": pre["venue"],
            "event_type": pre["event_type"],
            "price": pre["price"],
            "description": pre["description"],
            "source_channel": "yandex_afisha",
            # Город каталога — регион выдачи, не обязательно место события.
            "source_city": _detect_city(pre["venue"]) or post["_city"],
            # В выдаче Яндекс post.date — дата сеанса, не публикации.
            "post_date": None,
            "source_fetched_at": fetched_at,
            "image": download_image(post.get("image")),
            "source_url": pre["source_url"],
        }
        all_events.append(event)
        count += 1
    print(f"  Найдено событий: {count}")
    if source_stats is not None:
        source_stats["yandex_afisha"] = {
            "title": "Яндекс.Афиша", "posts": len(posts), "extracted": count,
            "urls": {event["source_url"] for event in all_events
                     if event.get("source_channel") == "yandex_afisha"},
        }


# Сопоставление жанров afisha.ru со словарём сайта (нижний регистр)
_AFISHA_GENRE_MAP = {
    "эстрада": "поп",
    "шансон": "поп",
    "электроника": "поп",
    "авторская песня": "авторская",
    "хип-хоп/рэп": "хип-хоп",
}
_SITE_GENRES = {
    "поп", "классика", "рок", "джаз", "метал", "другое", "интерактив",
    "этно", "поп-рок", "фолк", "русский рок", "авторская", "инди",
    "хип-хоп", "панк-рок", "каверы", "юмор", "хоровая", "фолк-метал",
    "шоу", "лаунж", "медитативная", "рок-поп", "народная",
}


def _normalize_afisha_genre(g):
    if not g:
        return None
    g = g.strip().lower()
    g = _AFISHA_GENRE_MAP.get(g, g)
    return g if g in _SITE_GENRES else None


def process_afisha_ru(all_events: list, source_stats: dict = None, source_updates: dict = None):
    from fetch_afisha_ru import fetch_all_crimea
    print("\nАфиша (afisha.ru) — крымские города...")
    posts = fetch_all_crimea()
    count = 0
    for post in posts:
        pre = post["_prefilled"]
        if source_updates is not None:
            source_updates[pre["source_url"]] = {"cancelled": _is_cancellation_text(post.get("text", ""))}
        event = {
            "date": pre["date"],
            "time": pre["time"],
            "artist": pre["artist"],
            "venue": pre["venue"],
            "event_type": pre["event_type"],
            "price": pre["price"],
            "description": pre["description"],
            "source_channel": "afisha_ru",
            "source_city": post["_city"],
            "post_date": datetime.now(timezone.utc).isoformat(),
            "image": download_image(post.get("image")),
            "source_url": pre["source_url"],
            "genre": _normalize_afisha_genre(pre.get("genre")),
        }
        all_events.append(event)
        count += 1
    print(f"  Найдено событий: {count}")
    if source_stats is not None:
        source_stats["afisha_ru"] = {
            "title": "Афиша.ru", "posts": len(posts), "extracted": count,
            "urls": {event["source_url"] for event in all_events
                     if event.get("source_channel") == "afisha_ru"},
        }


def process_afisha_goroda(all_events: list, source_stats: dict = None, source_updates: dict = None):
    from fetch_afisha_goroda import fetch_all_crimea
    print("\nАфиша Города — Керчь, Феодосия, Евпатория...")
    posts = fetch_all_crimea()
    for post in posts:
        pre = post["_prefilled"]
        if source_updates is not None:
            source_updates[pre["source_url"]] = {"cancelled": False}
        all_events.append({"date": pre["date"], "time": pre["time"], "artist": pre["artist"], "venue": pre["venue"], "event_type": "концерт", "price": pre["price"], "description": pre["description"], "source_channel": "afisha_goroda", "source_city": post["_city"], "post_date": datetime.now(timezone.utc).isoformat(), "image": download_image(post.get("image")), "source_url": pre["source_url"]})
    print(f"  Найдено событий: {len(posts)}")
    if source_stats is not None:
        source_stats["afisha_goroda"] = {"title": "Афиша Города", "posts": len(posts), "extracted": len(posts), "urls": {post["_prefilled"]["source_url"] for post in posts}}


# Жанр по source_channel (если канал всегда одного жанра)
_CHANNEL_GENRES: dict[str, str] = {
    "skazhitejazz": "джаз",
}

# Правила определения жанра по ключевым словам (порядок важен — специфичные раньше)
_GENRE_RULES: list[tuple[list[str], str]] = [
    (["фолк-метал", "folk metal"],                                             "фолк-метал"),
    (["панк", "punk"],                                                         "панк-рок"),
    (["метал", "metal", "radio tapok", "blackened"],                           "метал"),
    (["хип-хоп", "hip-hop", "хип хоп", "рэп", "rap"],                        "хип-хоп"),
    (["джаз", "jazz", "свинг", "swing"],                                      "джаз"),
    (["блюз", "blues", "blues night"],                                        "блюз"),
    (["симфони", "камерн", "опер", "сонат", "классическ"],                    "классика"),
    (["хор сретен", "мужской хор", "женский хор", "детский хор", "хоровой"], "хоровая"),
    (["оркестр русских народных", "народный оркестр"],                         "классика"),
    (["духовой оркестр", "эстрадно-духовой", "духовой ансамбль"],              "классика"),
    (["этно", "этническ", "уутай"],                                           "этно"),
    (["народн", "народная", "фолк", "folk"],                                   "фолк"),
    (["авторская", "авторские", "авторской"],                                  "авторская"),
    (["музыкальное лото", "угадыванием хитов", "музыкальный квиз"],           "интерактив"),
    (["инди", "indie"],                                                        "инди"),
    (["лаунж", "lounge"],                                                      "лаунж"),
    (["при свечах", "легенды 90", "легенды мтв", "легенды mtv", "суперхиты 90"], "поп"),
    (["поп-рок", "рок-поп", "pop-rock"],                                      "поп-рок"),
    (["русский рок", "русских рок", "каверы на рок", "рок-хиты", "рок хиты"],"русский рок"),
    (["рок", "rock"],                                                          "рок"),
    (["поп", "pop"],                                                           "поп"),
    (["квн", "юмор", "комедия", "стендап"],                                   "юмор"),
    (["кавер", "cover"],                                                       "каверы"),
    # — расширенные правила —
    (["трибьют", "tribute"],                                                   "рок"),
    (["киномаёвка", "кинофест"],                                               "поп"),
    (["песни побед", "день побед", "9 мая", "военн", "катюш"],                "поп"),
    (["виолончель", "cello", "виолончели"],                                    "классика"),
    (["скрипач", "скрипка", "скрипк"],                                         "классика"),
    (["пианин", "фортепиано", "рояль"],                                        "классика"),
    (["балет", "танц"],                                                        "другое"),
    (["кельтск", "средневеков", "барбакан"],                                   "фолк"),
    (["drum'n'bass", "drum and bass", "dnb", "breakbeat"],                    "поп"),
    (["trance", "goa trance", "транс"],                                        "поп"),
    (["jungle", "джангл"],                                                     "поп"),
    (["house", "хаус", "mtv hits", "mtv хиты"],                                "поп"),
    (["диско", "disco", "disco time"],                                         "поп"),
    (["dj-сет", "dj сет", "dj"],                                               "поп"),
    (["живая музыка на пляже", "живая музыка на набережной"],                  "поп"),
    (["настойк", "дегустац"],                                                  "другое"),
    (["сказки с оркестром", "незнайк"],                                        "классика"),
    (["чехов в музыке"],                                                       "классика"),
    (["песни любимого кино", "песни из кино"],                                 "поп"),
    (["самая красивая музыка"],                                                "классика"),
    (["танцуем все", "танцевальная вечеринка"],                                "поп"),
    (["открытие фестиваля", "открытие сезона"],                                "поп"),
]


def detect_genre(event: dict) -> "str | None":
    """Определяет жанр события по ключевым словам. Возвращает None если не удалось."""
    # 1. По каналу
    ch = (event.get("source_channel") or "").lower()
    for key, genre in _CHANNEL_GENRES.items():
        if key in ch:
            return genre

    # 2. По тексту — ищем в описании + артисте + event_type (в нижнем регистре)
    text = " ".join(filter(None, [
        event.get("description") or "",
        event.get("artist") or "",
        event.get("event_type") or "",
    ])).lower()

    for keywords, genre in _GENRE_RULES:
        if genre == "панк-рок":
            # Фамилия Панкратова не является названием музыкального жанра.
            if re.search(r"\b(?:панк|панкрок|постпанк|punk|punkrock|postpunk)\b", text):
                return genre
        elif any(kw in text for kw in keywords):
            return genre

    # 3. Фолбэк по event_type
    etype = (event.get("event_type") or "").lower()
    if etype in ("трибьют", "tribute"):
        return "рок"
    if etype == "вечеринка":
        return "поп"
    if etype == "фестиваль":
        return "рок"
    if etype == "концерт":
        return "поп"

    return None


def _extract_artist_from_description(desc: str) -> "str | None":
    """Пытается извлечь имя артиста из описания когда artist=null."""
    if not desc:
        return None
    import re

    # Паттерны: "Выступление X", "X выступает", "Концерт X", "Живая музыка X"
    patterns = [
        r"[Вв]ыступление\s+([А-ЯЁ][А-Яа-яё«»\s\-\.\,]+?)(?:\s+в\s+|\s+на\s+|\s+—\s+|\s+—\s+|\s+исполняет|\s+с\s+лидером|\s+—\s+|\s+\(|$)",
        r"([А-ЯЁ][А-Яа-яё«»\s\-\.\,]+?)\s+выступает",
        r"[Кк]онцерт\s+(?:дуэта\s+)?(?:группы\s+)?([А-ЯЁ][А-Яа-яё«»\s\-\.\,]+?)(?:\s+в\s+|\s+на\s+|\s+—\s+|\s+от\s+|$)",
        r"[Жж]ивая\s+музыка[:\s]+([А-ЯЁ][А-Яа-яё«»\s\-\.\,]+?)(?:\s+—\s+|\s+на\s+|\s+в\s+|$)",
        r"DJ\s+([А-ЯЁA-Za-z][А-Яа-яёA-Za-z0-9\s\-\,]+?)(?:\s+—\s+|\s+сет|\s+в\s+|$)",
        r"DJ-сет\s+(?:с\s+)?([А-ЯЁA-Za-z][А-Яа-яёA-Za-z0-9\s\-\,]+?)(?:\s+с\s+|\s+до\s+|$)",
        r"группа\s+«([^»]+)»",
        r"«([^»]+)»\s+исполняет",
    ]

    for pat in patterns:
        m = re.search(pat, desc)
        if m:
            artist = m.group(1).strip().rstrip(".,")
            if len(artist) > 2 and len(artist) < 80:
                return artist

    return None


# Безусловные плейсхолдеры, которые может вернуть _fallback_artist — не имя
# исполнителя, а тип мероприятия (в отличие от веток с извлечением реального
# названия из кавычек типа «Концерт «X»» — те МОГУТ совпасть с настоящим
# артистом, поэтому в этот список не входят).
_GENERIC_ARTIST_LITERALS = {
    "Музыкальное лото", "DJ-сет", "Звукотерапия", "Квартирник", "Спектакль",
    "Фестиваль", "Живой концерт", "Музыкальный вечер", "Летний концерт",
    "Живой звук", "Открытие сезона", "Литературно-музыкальная гостиная",
    "Открытие летнего сезона", "Вечеринка", "Дегустация",
    "Массовое мероприятие", "Этно-проект",
}


def _fallback_artist(event: dict) -> "str | None":
    """Фолбэк артиста по event_type и описанию.
    Возвращает None для случаев, где нет реального исполнителя
    (это не музыкальные мероприятия с конкретным артистом)."""
    import re
    etype = (event.get("event_type") or "").lower()
    desc = event.get("description") or ""
    desc_lower = desc.lower()

    # Музыкальное лото / квиз — не музыкальное мероприятие с артистом
    if "музыкальное лото" in desc_lower or "музыкальный квиз" in desc_lower:
        return None

    # DJ-сеты без имени — не конкретный артист
    if etype == "вечеринка" and ("dj" in desc_lower or "диджей" in desc_lower):
        return None

    # Звукотерапия / медитация — не концерт
    if "звукотерап" in desc_lower or "тибетск" in desc_lower or "гонг" in desc_lower:
        return None

    # Квартирник / акустика без имени — не конкретный артист
    if "квартирник" in desc_lower:
        return None

    # Театральная постановка / спектакль — может быть мюзикл/опера, берём название из кавычек
    if "спектакль" in desc_lower or "театральная постановка" in desc_lower:
        m = re.search(r"«([^»]+)»", desc)
        if m:
            return m.group(1)
        return None  # Не возвращаем "Спектакль" как артиста

    # Фестиваль — берём название из описания, если есть в кавычках
    if etype == "фестиваль":
        m = re.search(r"«([^»]+)»", desc)
        if m:
            return m.group(1)
        return None  # Не возвращаем "Фестиваль" как артиста

    # Концерт — ищем название в кавычках
    if etype == "концерт":
        m = re.search(r"[Кк]онцерт\s+«([^»]+)»", desc)
        if m:
            return m.group(1)
        m = re.search(r"«([^»]+)»", desc)
        if m:
            return m.group(1)
        # "Живой концерт X" / "Летний концерт" — не конкретный артист
        m = re.search(r"[Жж]ивой\s+концерт\s+«([^»]+)»", desc)
        if m:
            return m.group(1)
        return None  # Не возвращаем generic названия

    # Вечеринка — не конкретный артист
    if etype == "вечеринка":
        return None

    # Дегустация — не музыкальное мероприятие
    if "дегустац" in desc_lower:
        return None

    # Акция / массовое мероприятие
    if "акция" in desc_lower or "массовое" in desc_lower:
        return None

    # Этнокультурный проект / показы
    if "этнокультурн" in desc_lower or "показ" in desc_lower:
        return None

    return None


def is_generic_artist(event: dict) -> bool:
    """True, если event['artist'] — не имя исполнителя, а тип мероприятия
    («DJ-сет», «Музыкальное лото», «Фестиваль» и т.п.), либо событие явно
    помечено флагом artist_is_generic.

    Сверяется с фиксированным списком безусловных плейсхолдеров
    (_GENERIC_ARTIST_LITERALS), а не пересчитывает _fallback_artist заново —
    иначе ветки с извлечением реального названия из кавычек («Концерт «X»»)
    ложно считались бы generic, если название совпало с уже настоящим
    значением artist (так ловилось «Скажите Джаз» — реальная джаз-группа).
    Применим и к событиям без проставленного флага (старые записи в
    events.json из прошлых прогонов).
    """
    if event.get("artist_is_generic"):
        return True
    return (event.get("artist") or "").strip() in _GENERIC_ARTIST_LITERALS


# ── Справочник городов (cities.json) ──────────────────────────────────────────
# Единственный источник правды по городам. Из него строятся:
#   _CITY_CANON  — точное имя/алиас → каноническое имя (для сверки готовых значений)
#   _CITY_RE     — регэкспы с падежами → каноническое имя (для поиска в тексте)
CITIES_FILE = "cities.json"

with open(CITIES_FILE, encoding="utf-8") as _f:
    _CITIES = json.load(_f)

# Окончания для распознавания падежей русского города в свободном тексте
# (существительные + прилагательные-названия вроде «Научный»).
_CITY_ENDINGS = r"(?:ого|ому|ым|ых|ые|ый|ий|ой|ом|ем|ей|а|я|у|ю|е|ы|и|ь|й|)"


def _city_stem(word: str) -> str:
    """Основа слова для поиска с падежами: отбрасывает окончание прилагательного или гласную/ь/й."""
    w = word.lower()
    for suf in ("ый", "ий", "ой"):
        if w.endswith(suf) and len(w) > len(suf) + 2:
            return w[: -len(suf)]
    if w and w[-1] in "аяьйыиеою":
        w = w[:-1]
    return w


def _norm(text: str) -> str:
    return (text or "").strip().lower().replace("ё", "е")


_CITY_CANON: dict[str, str] = {}   # нормализованное имя/алиас → каноническое имя
_CITY_RE: list = []                # [(compiled_regex, каноническое_имя)] для _detect_city

for _entry in _CITIES:
    _canon = _entry["name"]
    for _form in [_canon] + _entry.get("aliases", []):
        _CITY_CANON[_norm(_form)] = _canon
        if _entry.get("slug") == "all":
            continue  # «Крым» — это fallback, из текста его не «распознаём»
        if " " in _form:
            _CITY_RE.append((re.compile(re.escape(_form.lower())), _canon))
        else:
            _CITY_RE.append(
                (re.compile(r"\b" + re.escape(_city_stem(_form)) + _CITY_ENDINGS + r"\b"), _canon)
            )


def _canon_city(raw):
    """Точное значение → каноническое имя из справочника или None."""
    return _CITY_CANON.get(_norm(raw)) if raw else None


def _detect_city(text: str):
    """Возвращает первое упомянутое место из справочника городов.

    Порядок записей в ``cities.json`` не должен влиять на результат. В адресе
    могут одновременно встречаться населённый пункт и район, например
    ``п. Научный, Бахчисарайский р-н``; местом события в таком случае является
    первое географическое название в адресе.
    """
    low = (text or "").lower().replace("ё", "е")
    matches: list[tuple[int, int, str]] = []
    for rx, canon in _CITY_RE:
        if match := rx.search(low):
            matches.append((match.start(), -len(match.group()), canon))
    return min(matches)[2] if matches else None


def resolve_city(event: dict, channel: dict, source_text: str = "") -> str:
    """Сохраняет явный город: неизвестный город отклонит финальная проверка."""
    raw_city = (event.get("city") or "").strip()
    if raw_city and not _canon_city(raw_city):
        return raw_city
    # Локация в исходном анонсе важнее регионального fallback модели.
    # Не реагируем на родной город музыкантов в скобках или в биографии.
    location = re.search(
        r"(?im)^\s*(?:📍\s*|(?:место|адрес)\s*:\s*)(?:г\.?\s*)?"
        r"(Новороссийск)(?:е|а)?\b", source_text,
    )
    source_location_applies = (
        location and _canon_city(raw_city) in (None, "Крым")
        and len(re.findall(r"(?im)^\s*(?:📍|(?:место|адрес)\s*:)", source_text)) == 1
    )
    if source_location_applies or re.search(r"(?i)\bНовороссийск(?:е|а)?\b", event.get("venue") or ""):
        return "Новороссийск"
    ch = _canon_city(channel.get("city"))
    # Канал может анонсировать выездное событие. Явно указанная
    # локация надёжнее города-владельца канала.
    explicit = (
        _detect_city(event.get("venue") or "")
        or _canon_city(event.get("city"))
        or _detect_city(event.get("description") or "")
    )
    return explicit or (ch if ch and ch != "Крым" else None) or "Крым"


def _normalize(text: str) -> str:
    if not text:
        return ""
    text = text.lower()
    text = re.sub(r"[«»\"'']", "", text)
    text = re.sub(r"[^\w\s]", "", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def _normalize_venue(text: str) -> str:
    """Нормализует название площадки: убирает тип (отель, resort, spa, palace)."""
    if not text:
        return ""
    text = text.lower()
    text = re.sub(r"[«»\"'']", "", text)
    text = re.sub(r"[^\w\s]", "", text, flags=re.UNICODE)
    text = {"boombox": "бумбокс", "бар бумбокс": "бумбокс"}.get(text.strip(), text)
    stops = {"отель", "resort", "spa", "palace", "дворец", "гостиница", "inn", "hotel", "club", "дк", "кдк", "дк ", "кдк ", "дом культуры", "дворец культуры", "театральный", "зал"}
    words = [w for w in text.split() if w not in stops]
    return " ".join(words).strip()


def _venue_match(v1: str, v2: str) -> bool:
    """Проверяет, относятся ли названия площадок к одному месту."""
    w1 = set(_normalize_venue(v1).split())
    w2 = set(_normalize_venue(v2).split())
    if not w1 or not w2:
        return False
    common = w1 & w2
    if common:
        return True
    # Падежные формы вроде «Лабиринт» / «лабиринта».
    return any(
        len(a) >= 5 and len(b) >= 5 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.86
        for a in w1 for b in w2
    )


def _split_artist_field(artist: str) -> list[str]:
    """Разбивает поле artist по запятым верхнего уровня — не внутри скобок/«».

    Наивный artist.split(",") ломает случаи вроде «Дуэт «МысКрыма»
    (Дмитрий Ванханов, Вета)», где запятая — часть перечисления внутри
    скобок, а не разделитель артистов.
    """
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in artist:
        if ch in "(«":
            depth += 1
            current.append(ch)
        elif ch in ")»":
            depth = max(0, depth - 1)
            current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return parts


_ARTIST_JOIN_RE = re.compile(
    r'\s+(и|&|\+|feat\.?|ft\.?|при участии|с участием)\s+', re.IGNORECASE,
)
_ARTIST_JOIN_WORDS = {"и", "&", "+", "feat", "feat.", "ft", "ft.",
                      "при участии", "с участием"}


def _artist_parts(name: str) -> list[str]:
    """Разбивает строку артиста на отдельные имена по разделителям."""
    # В названии трибьюта «и» соединяет авторов песен, а не участников
    # концерта. Сохраняем всю формулировку источника и её порядок.
    if re.search(r"(?:^|[—–:])\s*трибьют\b", name, re.IGNORECASE):
        return [name.strip()]
    # Режем по « и », « & », « + », «feat.», «ft.», «при участии», «с участием».
    # Запятую НЕ трогаем — она может быть частью названия или перечисления инструментов.
    # Как и для запятых, разделители внутри «названия» или (состава)
    # относятся к одному целому. Внешние союзы по-прежнему делят дуэты.
    result = []
    start = cursor = depth = 0
    for match in _ARTIST_JOIN_RE.finditer(name):
        for ch in name[cursor:match.start()]:
            if ch in "(«":
                depth += 1
            elif ch in ")»":
                depth = max(0, depth - 1)
        cursor = match.end()
        if depth == 0:
            result.append(name[start:match.start()])
            start = cursor
    result.append(name[start:])
    return [p.strip() for p in result
            if p.strip() and p.strip().lower() not in _ARTIST_JOIN_WORDS]


# Транслит для сравнения имён между кириллицей и латиницей (SHAMAN vs ШАМАН).
# Таблица та же, что в build_venues.py:slugify, для единообразия.
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _translit_key(text: str) -> str:
    return "".join(_TRANSLIT.get(ch, ch) for ch in _normalize(text))


def _artist_dedup_key(text: str) -> str:
    """Ключ названия для сопоставления карточек из разных афиш.

    Некоторые витрины отдают название события в поле ``artist`` с
    редакционной приставкой: «Концерт „Шансон Парад“». Для поиска дубля это
    тот же «Шансон-парад», поэтому убираем только *начальный* тип события.
    Середину названия не трогаем: так не склеятся разные программы.
    """
    key = _normalize(text)
    key = re.sub(
        r"^(?:концерт|шоу программа|концертная программа|музыкальный вечер)\s+",
        "",
        key,
    )
    return key.strip()


def _artist_set(event: dict) -> set:
    """Множество нормализованных имён артистов из события."""
    artist = event.get("artist") or ""
    names = set()
    for raw in _split_artist_field(artist):
        for name in _artist_parts(raw.strip()):
            n = _artist_dedup_key(name)
            # убираем префиксы «группа», «band» для лучшего сравнения
            for prefix in ("группа ", "band ", "группа «", "«"):
                if n.startswith(prefix):
                    n = n[len(prefix):].strip()
            if n:
                names.add(n)
                names.add(_translit_key(n))  # ловит кириллица/латиница дубли
                # Дефисы после нормализации исчезают («Шансон-парад»), а в
                # другой витрине между словами остаётся пробел («Шансон
                # Парад»). Добавляем сжатый вариант только для сопоставления.
                compact = re.sub(r"\s+", "", n)
                if compact != n:
                    names.add(compact)
                    names.add(_translit_key(compact))
    return names


def _field_count(e: dict) -> int:
    """Сколько непустых полей у события."""
    fields = ("date", "time", "artist", "event_type", "venue", "price", "description", "source_city")
    return sum(1 for f in fields if e.get(f))


@lru_cache(maxsize=1)
def _configured_source_roles() -> dict:
    path = Path(__file__).with_name("channels.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    roles = {}
    for kind, platform in (("channels", "telegram"), ("vk_channels", "vk"),
                           ("max_channels", "max"), ("instagram_channels", "instagram")):
        for channel in data.get(kind, []):
            label = str(channel.get("username") or channel.get("domain") or channel.get("chat_id") or "")
            roles[(platform, label.casefold())] = channel.get("type")
    web_roles = path.with_name("source_roles.json")
    if web_roles.exists():
        for entry in json.loads(web_roles.read_text(encoding="utf-8")).get("web", []):
            roles[("web_host", entry["host"].casefold())] = entry["role"]
    return roles


def _source_rank(event: dict) -> int:
    url = (event.get("source_url") or "").lower()
    platform = ("telegram" if url.startswith("https://t.me/") else
                "vk" if url.startswith(("https://vk.com/", "https://vk.ru/")) else
                "instagram" if "instagram.com/" in url else "web")
    roles = _configured_source_roles()
    role = roles.get((platform, str(event.get("source_channel") or "").casefold()))
    if platform == "web":
        # Роль сайта определяется точным HTTPS-хостом, а не меткой импортёра.
        try:
            parsed = urlsplit(url)
            if parsed.scheme == "https" and parsed.port in (None, 443):
                role = roles.get(("web_host", (parsed.hostname or "").removeprefix("www.")))
        except ValueError:
            role = None
    if role in {"artist", "organizer"}:
        return 0 if role == "artist" else 1
    if role == "venue":
        return 2
    if event.get("source_channel") in {"sckii", "mkc_sev", "sev_dkr", "krim_gf"}:
        return 3
    return 4 if platform == "web" else 5


def apply_verified_venue_city(event: dict) -> None:
    """Исправляет известную городскую витрину по подтверждённой площадке."""
    from build_venues import MERGE_MAP, VERIFIED_CITY_BY_SLUG, norm_key, slugify, strip_address
    raw_city = event.get("source_city")
    if raw_city and (not isinstance(raw_city, str) or _canon_city(raw_city) is None):
        return
    city = _canon_city(raw_city)
    if city not in (None, "Крым", "Симферополь", "Мраморное"):
        return
    name = norm_key(strip_address(event.get("venue") or "")[0])
    if city in (None, "Крым"):
        verified = VERIFIED_CITY_BY_SLUG.get(slugify(name))
        if verified and _canon_city(verified):
            event["source_city"] = verified
            return
    if MERGE_MAP.get(name) == "mramornaya-peschera":
        event["source_city"] = "Мраморное"
        event.setdefault("field_sources", {})["source_city"] = "https://sim.afishagoroda.ru/places/peshera-mramornaya"


def _legacy_yandex_date_stamp(event: dict) -> bool:
    return (event.get("source_channel") == "yandex_afisha"
            and bool(event.get("date")) and event.get("post_date") == event.get("date"))


def _source_recency(event: dict) -> str:
    if _legacy_yandex_date_stamp(event):
        return event.get("source_fetched_at") or event.get("source_last_checked_at") or ""
    return event.get("post_date") or event.get("source_fetched_at") or ""


def _merge_events(group: list[dict]) -> dict:
    group_sorted = sorted(group, key=_source_recency, reverse=True)
    most_recent = group_sorted[0]

    # Выбираем источник с самой полной информацией
    best = min(group_sorted, key=lambda e: (_source_rank(e), -_field_count(e)))

    merged = {}
    field_sources = {}
    for field in ("id", "date", "time", "artist", "event_type", "venue", "price", "description", "source_city", "source_channel", "genre"):
        candidates = sorted(group_sorted, key=_source_rank) if field in {"artist", "description", "genre"} else group_sorted
        for e in candidates:
            v = e.get(field)
            if v and str(v).strip():
                merged[field] = v
                if e.get("source_url"):
                    field_sources[field] = (e.get("field_sources") or {}).get(field, e["source_url"])
                break
        else:
            merged[field] = None
    merged["source_url"] = best.get("source_url") or most_recent.get("source_url")
    merged["source_channel"] = best.get("source_channel")
    merged["field_sources"] = field_sources
    conflicts = [item for event in group for item in event.get("source_conflicts", [])]
    official = [event for event in group if _source_rank(event) <= 3 and event.get("source_url")]
    for field in ("time", "source_city"):
        values = {}
        for event in official:
            value = event.get(field)
            if value:
                key = (_canon_city(value) or value) if field == "source_city" else value
                values.setdefault(str(key), []).append(event["source_url"])
        if len(values) > 1 and len({url for urls in values.values() for url in urls}) > 1:
            conflicts.append({"field": field, "values": values})
    if conflicts:
        unique = {json.dumps(item, ensure_ascii=False, sort_keys=True): item for item in conflicts}
        merged["source_conflicts"] = list(unique.values())[:10]

    merged["additional_sources"] = list(dict.fromkeys(
        link for e in group_sorted for link in [e.get("source_url"), *(e.get("additional_sources") or [])]
        if link and link != merged["source_url"]
    ))

    # Собираем все постеры
    all_images = []
    for e in group_sorted:
        img = e.get("image")
        if img and img not in all_images:
            all_images.append(img)
    # сначала картинка из лучшего источника
    best_img = best.get("image")
    if best_img and best_img in all_images:
        all_images.remove(best_img)
        all_images.insert(0, best_img)
    merged["images"] = all_images if all_images else None
    merged["image"] = all_images[0] if all_images else None
    if best.get("image"):
        merged["field_sources"]["image"] = best.get("source_url")
    locked_image = next((e for e in group_sorted if e.get("image_locked")), None)
    if locked_image:
        merged["image"] = locked_image.get("image")
        merged["images"] = locked_image.get("images")
        merged["image_locked"] = True
        for key in ("image_origin", "original_poster"):
            if locked_image.get(key):
                merged[key] = locked_image[key]
        merged["field_sources"]["image"] = (locked_image.get("field_sources") or {}).get("image", locked_image.get("source_url"))

    legacy_stamp = _legacy_yandex_date_stamp(most_recent)
    merged["post_date"] = None if legacy_stamp else most_recent.get("post_date")
    fetched_at = most_recent.get("source_fetched_at") or (
        most_recent.get("source_last_checked_at") if legacy_stamp else None)
    if fetched_at:
        merged["source_fetched_at"] = fetched_at

    # Служебные признаки сверки источника не должны пропадать, когда на
    # следующем прогоне свежая карточка склеивается с сохранённой. Иначе
    # безопасно применённое автоматическое обновление внезапно уйдёт в
    # модерацию при неизменившемся первоисточнике.
    if any(e.get("auto_updated") for e in group):
        merged["auto_updated"] = True
        for e in group_sorted:
            if e.get("auto_updated_fields"):
                merged["auto_updated_fields"] = e["auto_updated_fields"]
                break
    checked_at = [e.get("source_last_checked_at") for e in group if e.get("source_last_checked_at")]
    if checked_at:
        merged["source_last_checked_at"] = max(checked_at)
    # Если источник снова отдал карточку, это актуальная версия события и
    # прежняя отмена больше не должна скрывать её. При единственной карточке
    # (отменённый источник без новой версии) статус остаётся отменённым.
    if len(group) > 1:
        merged["source_status"] = "active"
        merged.pop("cancelled", None)
    elif most_recent.get("source_status"):
        merged["source_status"] = most_recent["source_status"]
        if most_recent.get("cancelled"):
            merged["cancelled"] = True
    return merged


def _bare_artist_key(text: str) -> str:
    """Нормализованное имя без префиксов группа/band."""
    k = _normalize(text)
    for p in ("группа", "band"):
        if k.startswith(p):
            k = k[len(p):].strip()
    return k


def _all_artists_generic(artist: str) -> bool:
    """True, если поле не содержит ни одного настоящего имени исполнителя."""
    if not artist:
        return True
    generic = {_bare_artist_key(value) for value in _GENERIC_ARTIST_LITERALS}
    for part in _split_artist_field(artist):
        for name in _artist_parts(part.strip()):
            bare = _bare_artist_key(name)
            if bare and bare not in generic:
                return False
    return True


_VALIDATION_LABELS = {
    "missing_date": "нет даты",
    "invalid_date": "неверный формат даты",
    "missing_artist": "нет исполнителя",
    "generic_artist": "вместо исполнителя указан тип события",
    "artist_too_long": "повреждённый/слишком длинный состав",
    "non_music": "не музыкальное событие",
    "unknown_city": "город отсутствует в справочнике",
    "missing_source": "нет ссылки на источник",
    "excluded_venue": "заведение исключено (вне Крыма)",
    "excluded_source": "анонс исключён редакцией",
    "excluded_artist": "артист исключён редакцией",
}


def load_excluded_venue_keys(path: "str | None" = None) -> set[str]:
    """Загружает точный стоп-лист площадок, которые находятся вне Крыма.

    В списке хранятся исходные названия и их варианты; сопоставление идёт по
    нормализованному названию площадки, без частичных совпадений.
    """
    path = path or EXCLUDED_VENUES_FILE
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return set()
    except (json.JSONDecodeError, OSError) as exc:
        print(f"⚠️  Не удалось прочитать стоп-лист заведений {path}: {exc}")
        return set()

    entries = data.get("venues", []) if isinstance(data, dict) else data
    keys = set()
    for entry in entries:
        names = [entry] if isinstance(entry, str) else [
            entry.get("name"), *(entry.get("aliases") or [])
        ] if isinstance(entry, dict) else []
        keys.update(_normalize_venue(name) for name in names if name)
    return keys


def _is_excluded_venue(event: dict) -> bool:
    venue_key = _normalize_venue(event.get("venue") or "")
    return bool(venue_key and venue_key in load_excluded_venue_keys())


def _is_excluded_source(event: dict) -> bool:
    """Точечные исключения постов не отключают весь афишный канал."""
    path = os.path.join(os.path.dirname(__file__), "excluded_sources.json")
    try:
        with open(path, encoding="utf-8") as f:
            entries = json.load(f)
    except FileNotFoundError:
        return False
    def key(url):
        return (url or "").rstrip("/").replace("https://vk.ru/", "https://vk.com/")
    return key(event.get("source_url")) in {key(entry["url"]) for entry in entries}


def load_excluded_artist_keys(path: "str | None" = None) -> set[str]:
    """Загружает редакционный стоп-лист артистов.

    Сопоставление идёт по точному имени (норм-ключ и транслит-ключ), а не по
    подстроке: «Шаман» и «SHAMAN» — одна запись, а «Шаманский оркестр» — нет.
    """
    path = path or os.path.join(os.path.dirname(__file__), EXCLUDED_ARTISTS_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return set()
    except (json.JSONDecodeError, OSError) as exc:
        print(f"⚠️  Не удалось прочитать стоп-лист артистов {path}: {exc}")
        return set()

    entries = data.get("artists", []) if isinstance(data, dict) else data
    keys: set[str] = set()
    for entry in entries:
        if isinstance(entry, str):
            names = [entry]
        elif isinstance(entry, dict):
            names = [entry.get("name"), *(entry.get("aliases") or [])]
        else:
            names = []
        for name in names:
            if name:
                keys.add(_normalize(name))
                keys.add(_translit_key(name))
    return keys


def _artist_name_keys(name: str) -> set[str]:
    """Ключи каждого отдельного исполнителя из поля artist."""
    keys: set[str] = set()
    for part in _split_artist_field(name):
        for piece in _artist_parts(part.strip()):
            piece = piece.strip()
            if not piece:
                continue
            keys.add(_normalize(piece))
            keys.add(_translit_key(piece))
    return keys


def _is_excluded_artist(event: dict) -> bool:
    artist = (event.get("artist") or "").strip()
    return bool(artist and _artist_name_keys(artist) & load_excluded_artist_keys())


def drop_excluded_artists(events: list[dict]) -> tuple[list[dict], list[dict]]:
    """Убирает карточки исключённых артистов, включая возвращённый архив.

    retain_existing_events восстанавливает строки, которых нет в новом проходе,
    поэтому фильтр проверки недостаточно: исключение применяется ещё раз уже к
    готовому списку. Возвращает (оставшиеся, удалённые) для отчёта.
    """
    kept: list[dict] = []
    removed: list[dict] = []
    for event in events:
        (removed if _is_excluded_artist(event) else kept).append(event)
    return kept, removed


def _event_validation_reason(event: dict) -> "str | None":
    """Возвращает первую причину отказа или None для готового события."""
    if not event.get("date"):
        return "missing_date"
    if _valid_date_or_none(event.get("date")) is None:
        return "invalid_date"
    artist = (event.get("artist") or "").strip()
    if is_placeholder_title(artist):
        return "missing_artist"
    if _all_artists_generic(artist):
        return "generic_artist"
    if len(artist) > 180:
        return "artist_too_long"
    if _is_refusal_event(event):
        return "non_music"
    if _is_excluded_artist(event):
        return "excluded_artist"
    if _is_excluded_source(event):
        return "excluded_source"
    if _is_excluded_venue(event):
        return "excluded_venue"
    if _canon_city(event.get("source_city")) is None:
        return "unknown_city"
    if not (event.get("source_url") or "").strip():
        return "missing_source"
    return None


def prepare_descriptions(events: list[dict]) -> None:
    """Сохраняем неполные карточки для ручной проверки в moderation_queue."""
    reason = "Нет описания в источнике — проверьте краткую сводку"
    for event in events:
        previous = event.pop("description_summary", None)
        if previous and event.get("editorial_review") == reason:
            event.pop("editorial_review")
        description = event.get("description")
        if (description or "").strip() and description != previous:
            continue
        summary = " · ".join(str(event[key]).strip() for key in
                             ("artist", "venue", "source_city", "date", "time")
                             if event.get(key))
        event["description"] = event["description_summary"] = summary
        event["editorial_review"] = event.get("editorial_review") or reason
        event["needs_review"] = True
        print(f"На проверку без описания: {event.get('id')} — {summary}")


def validate_events(events: list[dict]) -> tuple[list[dict], Counter]:
    """Единый шлюз перед записью events.json."""
    accepted: list[dict] = []
    rejected: Counter = Counter()
    for event in events:
        # Дедупликация старых данных могла ошибочно присоединить стендап к
        # настоящему концерту той же даты и площадки. Удаляем только такую
        # примесь, сохраняя реальных исполнителей события.
        artist_parts = _split_artist_field(event.get("artist") or "")
        music_parts = [part.strip() for part in artist_parts
                       if not _normalize(part).startswith(("standup", "стендап", "музлото"))]
        if music_parts != [part.strip() for part in artist_parts]:
            event["artist"] = ", ".join(music_parts) or None
        reason = _event_validation_reason(event)
        if reason:
            rejected[reason] += 1
        else:
            accepted.append(event)
    return accepted, rejected


def discard_past_events(events: list[dict], today=None) -> list[dict]:
    """Отбрасывает вновь найденные события, которые уже завершились.

    Архивные карточки из events.json сюда не передаются: они сохраняются при
    объединении с результатами нового прохода. Так сайт хранит историю, но
    парсер не создаёт новые карточки задним числом.
    """
    today = today or moscow_today()
    return [event for event in events if (event.get("date") or "") >= today]


def _print_validation_report(total: int, accepted: int, rejected: Counter,
                             restored: int = 0) -> None:
    print(f"Финальная проверка: до проверки {total}, принято {accepted}, "
          f"отклонено {sum(rejected.values())}")
    if restored:
        print(f"  Возвращено из архива после проверки: {restored}")
    for reason, count in rejected.items():
        print(f"  Отклонено — {_VALIDATION_LABELS[reason]}: {count}")


def _artists_look_alike(a: str, b: str) -> bool:
    """Ловит опечатки и пояснения в скобках у одного артиста."""
    ka = _bare_artist_key(re.sub(r"\([^)]*\)", "", a))
    kb = _bare_artist_key(re.sub(r"\([^)]*\)", "", b))
    if not ka or not kb:
        return False
    if ka in kb or kb in ka:
        return True
    # 0.86 склеивал разные короткие названия с общим префиксом вроде
    # «Артист А» / «Артист Б». Для опечаток нужен более строгий порог;
    # варианты «артист + программа» обрабатываются отдельным правилом ниже.
    return difflib.SequenceMatcher(None, ka, kb).ratio() >= 0.93


def _artist_is_program_suffix_variant(a: str, b: str) -> bool:
    """True для «Артист» / «Артист. Название программы», но не равных имён."""
    ka = _bare_artist_key(re.sub(r"\([^)]*\)", "", a))
    kb = _bare_artist_key(re.sub(r"\([^)]*\)", "", b))
    if not ka or not kb or ka == kb:
        return False
    short, long = sorted((ka, kb), key=len)
    return len(short.split()) >= 2 and long.startswith(short + " ")


def _descriptions_look_alike(a: dict, b: dict) -> bool:
    """Сравнивает варианты короткого анонса одной программы.

    Вызывается только после совпадения даты и площадки, поэтому не склеивает
    независимые концерты, а ловит перепосты вроде «Джазового пикника» и
    «Джазового пикника с дуэтом».
    """
    left = _normalize(a.get("description") or "")
    right = _normalize(b.get("description") or "")
    if not left or not right:
        return False
    short = min(left, right, key=len)
    return len(short) >= 18 and (left in right or right in left)


def _times_are_compatible(left: str, right: str) -> bool:
    """Возвращает True, если время не противоречит совпадению события.

    Отсутствующее время не считаем конфликтом: один источник нередко знает
    только дату. Два разных явно указанных времени — надёжный признак разных
    сеансов, даже если артист и площадка совпадают.
    """
    return not left or not right or left == right


def _same_curated_venue(a: dict, b: dict) -> bool:
    """Только явные варианты одной площадки в подтверждённом городе."""
    try:
        from build_venues import MERGE_MAP, MERGE_META, norm_key
    except ModuleNotFoundError as error:
        if error.name != "build_venues":
            raise
        return False
    # Не отбрасываем адрес, зал или филиал, которых нет в карте вариантов.
    left, right = norm_key(a["venue"]), norm_key(b["venue"])
    key = MERGE_MAP.get(left)
    if not key or key != MERGE_MAP.get(right) or re.search(r"\b(?:зал|сцена)\b", left + " " + right):
        return False
    city = _canon_city(a.get("source_city"))
    return bool(city and city != "Крым" and city == _canon_city(b.get("source_city")) == MERGE_META[key][1])


def _same_program(a: dict, b: dict) -> bool:
    """Сравниваем содержательные слова независимо от порядка в заголовке."""
    generic = {"концерт", "шоу", "оркестр", "при", "свечах", "сиянии", "группа"}

    def words(value: str) -> set[str]:
        return set(re.findall(r"[^\W_]+", value.casefold().replace("ё", "е"))) - generic

    for left in (a.get("title"), a.get("artist")):
        for right in (b.get("title"), b.get("artist")):
            if not left or not right:
                continue
            lwords, rwords = words(left), words(right)
            if len(lwords & rwords) >= 3 and (lwords <= rwords or rwords <= lwords):
                return True
    return False


def _events_are_duplicates(a: dict, b: dict) -> bool:
    """Единый критерий содержательного дубля для парсера и проверок данных."""
    if not a.get("date") or a.get("date") != b.get("date"):
        return False

    ai, aj = _artist_set(a), _artist_set(b)
    vi, vj = a.get("venue") or "", b.get("venue") or ""
    ti, tj = a.get("time") or "", b.get("time") or ""
    same_artist = bool(ai and aj and ai & aj)
    same_venue = bool(vi and vj and _venue_match(vi, vj))
    # Не расширяем нечёткие правила ниже: для нового совпадения по
    # справочнику нужны точное время и одинаковый состав.
    if (vi and vj and not same_venue and ti and ti == tj and ai and ai == aj
            and not is_generic_artist(a) and not is_generic_artist(b)
            and _same_curated_venue(a, b)):
        return True
    times_compatible = _times_are_compatible(ti, tj)
    same_source = bool(a.get("source_url") and a.get("source_url") == b.get("source_url"))

    city = _canon_city(a.get("source_city"))
    if vi and vj and ti and ti == tj and (
        (city and city != "Крым" and city == _canon_city(b.get("source_city"))
         and (_normalize_venue(vi) == _normalize_venue(vj) or _same_curated_venue(a, b)))
        or (same_source and same_venue)
    ):
        if _same_program(a, b):
            return True
        if same_source:
            # Каталог может вернуть заголовок программы вместо имени исполнителя.
            for title_row, described_row in ((a, b), (b, a)):
                title = _normalize(title_row.get("title") or title_row.get("artist") or "").removeprefix("концерт ")
                description = _normalize(described_row.get("description") or "")
                if len(title.split()) >= 3 and f" {title} " in f" {description} ":
                    return True

    # Один пост может содержать расписание нескольких концертов в один день.
    # Поэтому URL+дата недостаточны: склеиваем только повтор одного и того же
    # извлечения, когда имена не противоречат друг другу, а площадка и время
    # либо совпадают, либо отсутствуют в одном из вариантов.
    if same_source:
        # Один анонс может назвать группу по-разному: «Rammlied» и
        # «RAMMSTEIN tribute by Rammlied». Это всё ещё один концерт, если
        # площадка и время не противоречат друг другу. Не опираемся только
        # на URL+дату: в афишном посте вполне могут быть разные артисты.
        artists_compatible = (
            same_artist
            or not ai
            or not aj
            or _artists_look_alike(a.get("artist") or "", b.get("artist") or "")
            or _artist_is_program_suffix_variant(
                a.get("artist") or "", b.get("artist") or ""
            )
        )
        venues_compatible = not vi or not vj or same_venue
        return artists_compatible and venues_compatible and times_compatible

    ci = (a.get("source_city") or "").strip().lower()
    cj = (b.get("source_city") or "").strip().lower()
    different_cities = bool(ci and cj and ci != cj)
    if different_cities:
        # «Крым» — не город, а региональный fallback для источников без
        # собственной геопривязки. Если второй источник указывает конкретный
        # город и совпадают и состав, и площадка, это один концерт; требовать
        # ещё время или общий постер здесь нельзя — их часто нет в репосте.
        regional_fallback = _canon_city(ci) == "Крым" or _canon_city(cj) == "Крым"
        if regional_fallback:
            return same_artist and same_venue and times_compatible
        # Канал иногда проставляет свой город выездному событию. Через границу
        # городов объединяем лишь при тройном подтверждении и общем постере,
        # чтобы не склеить два настоящих концерта одного артиста в один день.
        images_a = set(a.get("images") or ([a.get("image")] if a.get("image") else []))
        images_b = set(b.get("images") or ([b.get("image")] if b.get("image") else []))
        return same_artist and same_venue and bool(ti and tj and ti == tj) and bool(images_a & images_b)

    if same_artist and same_venue and times_compatible:
        return True
    # Витрины часто по-разному пишут название одной программы: «Олена Уутай»
    # и «Олена Уутай. Магия Севера». Если артист совпадает нечётко, город и
    # точное время одинаковы, это физически один концерт даже при разных
    # вариантах названия площадки.
    if ti and tj and ti == tj and _artist_is_program_suffix_variant(
        a.get("artist") or "", b.get("artist") or ""
    ):
        return True
    if same_venue and times_compatible and _artists_look_alike(
        a.get("artist") or "", b.get("artist") or ""
    ):
        return True
    if same_venue and times_compatible and _descriptions_look_alike(a, b):
        return True
    if same_venue:
        desc_a = _normalize(a.get("description") or "")
        desc_b = _normalize(b.get("description") or "")
        # «Blackened» и «Metallica tribute by Blackened» могут прийти из
        # разных источников как название группы и как название программы.
        # В этом случае название одного события прямо присутствует в
        # описании другого; при совпавшей площадке и дате это дубль.
        return times_compatible and bool(
            (ai and any(name in desc_b for name in ai))
            or (aj and any(name in desc_a for name in aj))
        )
    return False


def _preserve_editorial_fields(result: dict, group: list[dict]) -> None:
    """Сохраняет подтверждённые поля, источники и историю склейки при повторном сборе."""
    review = next((row["editorial_review"] for row in group if row.get("editorial_review")), None)
    if review:
        result["editorial_review"] = review
    for key in ("additional_sources", "merged_ids"):
        values = [value for row in [result, *group] for value in (row.get(key) or []) if isinstance(value, str)]
        if values:
            result[key] = list(dict.fromkeys(values))
    if not result.get("ticket_url"):
        ticket = next((row["ticket_url"] for row in group if row.get("ticket_url")), None)
        if ticket:
            result["ticket_url"] = ticket
    # Входящая выдача модели не может сама закрепить поля нового события.
    locked = {}
    for row in group:
        if not row.get("id"):
            continue
        for key in ("artist", "venue", "source_city", "price", "description", "genre", "time", "date", "title", "ticket_url", "source_url"):
            if key in (row.get("editorial_fields") or []) and key in row and key not in locked:
                locked[key] = row[key]
                if row.get("source_url"):
                    result.setdefault("field_sources", {})[key] = (row.get("field_sources") or {}).get(key, row["source_url"])
    if locked:
        result.update(locked)
        result["editorial_fields"] = list(locked)


def _merge_group(group: list[dict]) -> dict:
    """Мёрджит группу событий: объединяет артистов, берёт лучшие поля."""
    merged = _merge_events(group)
    seen: set = set()
    artists: list = []
    for e in group:
        for a in _split_artist_field(e.get("artist") or ""):
            for name in _artist_parts(a.strip()):
                bare = re.sub(r"\s+", "", _artist_dedup_key(_bare_artist_key(name)))
                if not name or bare in seen:
                    continue
                seen.add(bare)
                # проверяем, не является ли это имя вариацией уже добавленного
                is_sub = False
                for other in artists[:]:
                    obare = re.sub(r"\s+", "", _artist_dedup_key(_bare_artist_key(other)))
                    if bare and obare and (bare in obare or obare in bare):
                        if len(bare) >= len(obare):
                            artists.remove(other)
                        else:
                            is_sub = True
                            break
                if not is_sub:
                    artists.append(name)
    merged["artist"] = ", ".join(artists) if artists else None
    _preserve_editorial_fields(merged, group)
    return merged


# Только подтверждённые дубли отдельных анонсов. Старые ссылки сохраняем,
# а устаревшие цену и дату не подмешиваем в новую карточку при повторном сборе.
MERGED_ANNOUNCEMENTS = {
    # Архив: один пост — один концерт, сверено с официальной недельной афишей.
    "https://t.me/afisha_payberry/1623": ("f4cad0ef", "196a1c6e"),
    "https://vk.com/wall-221587243_2489": ("7940ff36", "e1411024"),
    "https://vk.com/wall-233167471_1000": ("9dd6645a", "0c6fc9b2"),
    # Концерт 22.11 в «У Чёрного моря»: два поста об одном вечере (1160 и
    # 1176). Основной адрес — исправленная архивная карточка 4744bf0a.
    "https://vk.com/wall-233167471_1176": ("596d5770", "4744bf0a"),
}


# Решения об отдельных сеансах. Одна ссылка может вести на целую неделю.
with open(os.path.join(os.path.dirname(__file__), "merged_events.json"), encoding="utf-8") as _f:
    MERGED_SESSIONS = json.load(_f)


def _merged_session(event: dict) -> bool:
    url = (event.get("source_url") or "").split("?")[0].rstrip("/").replace("https://vk.ru/", "https://vk.com/")
    return any(event.get("id") != rule["target"] and url == rule["url"]
               and event.get("date") == rule["date"]
               and ("time" not in rule or event.get("time") == rule["time"])
               and ("times" not in rule or event.get("time") in rule["times"])
               and event.get("artist") == rule["artist"] for rule in MERGED_SESSIONS)


def deduplicate_events(events: list[dict]) -> list[dict]:
    # Union-Find объединяет только подтверждённые дубли. Нельзя предварительно
    # схлопывать URL+дату: один недельный пост нередко содержит несколько
    # концертов в один день.
    stage1 = [
        e for e in events
        if (e.get("source_url") or "").rstrip("/").replace("https://vk.ru/", "https://vk.com/")
        not in MERGED_ANNOUNCEMENTS and not _merged_session(e)
    ]

    n = len(stage1)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        parent[find(x)] = find(y)

    # Индексируем по дате для эффективности
    by_date: dict[str, list[int]] = {}
    for i, e in enumerate(stage1):
        by_date.setdefault(e.get("date") or "", []).append(i)

    for indices in by_date.values():
        for a in range(len(indices)):
            for b in range(a + 1, len(indices)):
                i, j = indices[a], indices[b]
                if _events_are_duplicates(stage1[i], stage1[j]):
                    union(i, j)

    groups: dict[int, list[dict]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(stage1[i])

    return [_merge_group(g) if len(g) > 1 else g[0] for g in groups.values()]


def reconcile_source_updates(existing: list[dict], fresh: list[dict], source_updates: dict[str, dict],
                             today=None) -> tuple[list[dict], list[dict]]:
    """Автоматически применяет однозначные изменения уже опубликованных событий.

    Сверка безопасна только когда у ссылки ровно одна будущая старая и одна
    свежая карточка. Недельные афиши и прочие неоднозначные источники не
    изменяются автоматически.
    """
    today = today or moscow_today()
    old_by_url: dict[str, list[dict]] = {}
    fresh_by_url: dict[str, list[dict]] = {}
    for event in existing:
        url = event.get("source_url")
        if url and (event.get("date") or "") >= today:
            old_by_url.setdefault(url, []).append(event)
    for event in fresh:
        url = event.get("source_url")
        if url:
            fresh_by_url.setdefault(url, []).append(event)

    remove_old_ids: set[int] = set()
    remove_fresh_ids: set[int] = set()
    replacements: list[dict] = []
    checked_at = datetime.now(timezone.utc).isoformat()
    tracked = ("date", "time", "artist", "venue", "price", "description", "source_city", "event_type", "genre")

    for url, update in source_updates.items():
        old_group = old_by_url.get(url, [])
        if not old_group:
            continue
        if update.get("cancelled"):
            for old in old_group:
                cancelled = dict(old)
                cancelled["source_status"] = "cancelled"
                cancelled["cancelled"] = True
                cancelled["source_last_checked_at"] = checked_at
                replacements.append(cancelled)
                remove_old_ids.add(id(old))
            for event in fresh_by_url.get(url, []):
                remove_fresh_ids.add(id(event))
            continue

        new_group = fresh_by_url.get(url, [])
        if update.get("weekly_schedule") or len(old_group) != 1 or len(new_group) != 1:
            continue
        old, new = old_group[0], new_group[0]
        # Неполное распознавание афиши не отменяет подтверждённый анонс.
        # Отмены обрабатываются выше только по явному сигналу источника.
        new_date = new.get("date")
        try:
            valid_date = isinstance(new_date, str) and date.fromisoformat(new_date).isoformat() == new_date
        except ValueError:
            valid_date = False
        if not valid_date or new_date < today or not new.get("artist"):
            continue
        updated = dict(new)
        _preserve_editorial_fields(updated, [old, new])
        changed_fields = [field for field in tracked if old.get(field) != updated.get(field)]
        # Редактирование отменённого поста обратно в актуальную карточку
        # восстанавливает событие, даже если остальные поля не менялись.
        if not changed_fields and old.get("source_status") != "cancelled":
            continue
        if old.get("image_locked"):
            updated["image"] = old.get("image")
            updated["images"] = old.get("images")
            updated["image_locked"] = True
            for key in ("image_origin", "original_poster"):
                if old.get(key):
                    updated[key] = old[key]
        updated["id"] = old.get("id")
        updated["source_status"] = "active"
        updated["source_last_checked_at"] = checked_at
        updated["auto_updated"] = True
        updated["auto_updated_fields"] = changed_fields
        replacements.append(updated)
        remove_old_ids.add(id(old))
        remove_fresh_ids.add(id(new))

    existing_out = [event for event in existing if id(event) not in remove_old_ids]
    fresh_out = [event for event in fresh if id(event) not in remove_fresh_ids]
    existing_out.extend(replacements)
    return existing_out, fresh_out


def preserve_past_events(existing: list[dict], candidate: list[dict], today=None) -> list[dict]:
    """Не даёт новым проходам парсера менять уже прошедшую афишу.

    Источники иногда исправляют старые публикации или возвращают похожую
    карточку с тем же днём. История сайта от этого не должна переписываться:
    уточнения применяются только к событиям сегодняшнего дня и будущим.
    """
    today = today or moscow_today()
    archived = {
        event["id"]: dict(event)
        for event in existing
        if event.get("id") and (event.get("date") or "") < today
    }
    if not archived:
        return candidate

    result = []
    seen_ids = set()
    for event in candidate:
        event_id = event.get("id")
        if event_id in archived:
            result.append(archived[event_id])
            seen_ids.add(event_id)
        else:
            result.append(event)
    # Если дедупликация ошибочно поглотила старую карточку, возвращаем её
    # ровно в прежнем виде, а не создаём новую версию из свежих данных.
    result.extend(event for event_id, event in archived.items() if event_id not in seen_ids)
    return result


def _source_recheck_due(event: dict, now: datetime) -> bool:
    checked_at = event.get("source_last_checked_at")
    if not checked_at:
        return True
    try:
        checked = datetime.fromisoformat(str(checked_at).replace("Z", "+00:00"))
        if checked.tzinfo is None:
            checked = checked.replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return now - checked.astimezone(timezone.utc) >= SOURCE_RECHECK_INTERVAL


def recheck_published_telegram_sources(existing: list[dict], tg_channels: list[dict],
                                       source_updates: dict[str, dict], today=None,
                                       now=None) -> list[dict]:
    """Точечно читает старые будущие Telegram-посты и возвращает новые карточки.

    Результат следует передать в ``reconcile_source_updates`` вместе с обычной
    выдачей. Безопасный режим: максимум ``MAX_SOURCE_RECHECKS_PER_RUN`` постов,
    только известные каналы, только раз в сутки. Для афиши с несколькими
    карточками из одного поста читается лишь признак отмены: автоматическое
    переизвлечение там неоднозначно и может создать ложные дубли.
    """
    today = today or moscow_today()
    now = now or datetime.now(timezone.utc)
    channels_by_username = {str(channel.get("username")): channel for channel in tg_channels
                            if channel.get("username")}
    by_url: dict[str, list[dict]] = {}
    for event in existing:
        url = event.get("source_url") or ""
        match = _TELEGRAM_POST_URL_RE.fullmatch(url)
        if not match or (event.get("date") or "") < today or url in source_updates:
            continue
        username = match.group(1)
        if username not in channels_by_username or not _source_recheck_due(event, now):
            continue
        by_url.setdefault(url, []).append(event)

    # Сначала непроверенные посты, затем самые давно проверявшиеся. Это не даёт
    # одному каналу вытеснять остальной архив при каждом запуске.
    def recheck_order(item):
        url, events = item
        stamps = [event.get("source_last_checked_at") for event in events
                  if event.get("source_last_checked_at")]
        return (bool(stamps), min(stamps) if stamps else "", url)

    selected = sorted(by_url.items(), key=recheck_order)[:MAX_SOURCE_RECHECKS_PER_RUN]
    if not selected:
        return []
    print(f"\nТочечная сверка старых анонсов: до {len(selected)} постов")

    posts_by_channel: dict[str, list[dict]] = {}
    for source_url, old_group in selected:
        post = fetch_telegram_post(source_url)
        if post is None:
            continue
        # Даже если текст не изменился, сохраняем момент успешной проверки.
        # Иначе каждый запуск снова выбирал бы один и тот же старый пост,
        # не доходя до остальных анонсов из архива.
        checked_at = now.astimezone(timezone.utc).isoformat()
        for event in old_group:
            event["source_last_checked_at"] = checked_at
        source_updates[source_url] = {"cancelled": _is_cancellation_text(post.get("text", ""))}
        # Отмена безопасно применяется ко всем карточкам из одного поста.
        # Неотменённую недельную афишу не разбираем автоматически: при её
        # редактуре нельзя однозначно сопоставить старые и новые строки.
        if len(old_group) != 1 or source_updates[source_url]["cancelled"]:
            continue
        username = _TELEGRAM_POST_URL_RE.fullmatch(source_url).group(1)
        posts_by_channel.setdefault(username, []).append(post)

    refreshed = []
    for username, posts in posts_by_channel.items():
        channel = channels_by_username[username]
        process_channels(
            [channel], refreshed, lambda _channel, items=posts: items,
            days_back=0, source_updates=source_updates,
        )
    return refreshed


def _fetch_images_from_url(url: str) -> list[str]:
    """Fetches all image URLs from a Telegram post."""
    if not url or "t.me/" not in url:
        return []
    try:
        resp = httpx.get(url, headers={"User-Agent": "Mozilla/5.0"},
                         follow_redirects=True, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        images = []
        for wrap in soup.select(".tgme_widget_message_photo_wrap"):
            style = wrap.get("style", "")
            if "url(" in style:
                img_url = style.split("url('")[-1].split("')")[0]
                if img_url and img_url not in images:
                    images.append(img_url)
        return images
    except Exception:
        return []


def _redistribute_images(events: list[dict]) -> int:
    """Восстанавливает общие афиши актуальных событий, сохраняя назначенные."""
    by_url = {}
    for event in events:
        url = event.get("source_url", "")
        if url:
            by_url.setdefault(url, []).append(event)
    updated = 0
    for url, group in by_url.items():
        missing = [e for e in group if (e.get("date") or "") >= moscow_today()
                   and not e.get("image") and not e.get("images")]
        if not missing:
            continue
        local = list(dict.fromkeys(
            path for e in group
            for path in ([e.get("image")] + list(e.get("images") or []))
            if path and os.path.isfile(path.lstrip("/"))
        ))
        if not local:
            for raw_url in _fetch_images_from_url(url):
                path = download_image(raw_url)
                if path and path not in local:
                    local.append(path)
        if local:
            _assign_event_images(missing, local, multi_image_post=len(local) > 1)
            updated += len(missing)
    return updated


def _drop_unpublished_image_links(events: list[dict]) -> int:
    """Убирает из событий постеры, которых нет среди публикуемых файлов.

    Это защищает и новые загрузки, и архив: временная ссылка источника не
    должна попадать в events.json, иначе проверка релиза справедливо считает
    её отсутствующим локальным файлом.
    """
    removed = 0
    prefix = f"/{IMAGES_DIR}/"
    for event in events:
        image = event.get("image")
        if image and (not isinstance(image, str) or not image.startswith(prefix)
                      or not os.path.isfile(image.lstrip("/"))):
            event["image"] = None
            removed += 1

        images = event.get("images")
        if images:
            published = [path for path in images
                         if isinstance(path, str) and path.startswith(prefix)
                         and os.path.isfile(path.lstrip("/"))]
            if published != images:
                removed += len(images) - len(published)
            event["images"] = published or None
            if not event.get("image") and published:
                event["image"] = published[0]
    return removed


def _download_all_images(posts: list[dict]) -> dict[str, list[str]]:
    """Скачивает все картинки из постов. Возвращает url -> [local_paths...]."""
    result = {}
    for post in posts:
        urls = list(post.get("images") or [])
        if post.get("image") and post["image"] not in urls:
            urls.insert(0, post["image"])
        if post.get("thumbnail") and post["thumbnail"] not in urls:
            urls.append(post["thumbnail"])
        if urls:
            local = []
            for u in urls:
                p = download_image(u)
                if p:
                    local.append(p)
            result[post.get("url") or ""] = local
    return result


def _ocr_image_text(image_path: str) -> str:
    """Читает текст афиши локально; ошибка OCR не превращается в чужой постер."""
    path = Path(image_path.lstrip("/"))
    if not path.is_file():
        return ""
    try:
        result = subprocess.run(
            ["tesseract", str(path), "stdout", "-l", "rus+eng", "--psm", "11"],
            capture_output=True, text=True, timeout=25, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


_POSTER_DATE = re.compile(r"(?<!\w)([0-3\dOО]{1,2})\s*[./|\\-]\s*([0-1\dOО]{1,2})(?!\d)", re.IGNORECASE)
_POSTER_MONTH = re.compile(
    r"(?<!\w)([0-3]?\d)\s+(января|февраля|марта|апреля|мая|июня|июля|августа|"
    r"сентября|октября|ноября|декабря)", re.IGNORECASE,
)
_POSTER_TIME = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.]([0-5]\d)(?!\d)")
_GENERIC_POSTER_WORDS = {"концерт", "трибьют", "группа", "проект", "программа",
                         "музыкальный", "музыкальная", "вечер", "трио", "шоу"}


def _poster_dates(text: str) -> set[tuple[int, int]]:
    dates = set()
    for match in _POSTER_DATE.finditer(text):
        try:
            day = int(match[1].replace("O", "0").replace("О", "0").replace("o", "0").replace("о", "0"))
            month = int(match[2].replace("O", "0").replace("О", "0").replace("o", "0").replace("о", "0"))
            date(2000, month, day)
        except ValueError:
            continue
        dates.add((day, month))
    for match in _POSTER_MONTH.finditer(text):
        dates.add((int(match[1]), _MONTH_NUMBER[match[2].lower()]))
    return dates


def _poster_artist_overlap(artist: str, poster_text: str) -> int:
    title_tokens = {word for word in re.findall(r"[a-zа-яё]{4,}", (artist or "").lower().replace("ё", "е"))
                    if word not in _GENERIC_POSTER_WORDS}
    poster_tokens = set(re.findall(r"[a-zа-яё]{4,}", poster_text.lower().replace("ё", "е")))
    return sum(any(word == other or (len(word) >= 5 and len(other) >= 5
                                    and difflib.SequenceMatcher(None, word, other).ratio() >= 0.8)
                   for other in poster_tokens) for word in title_tokens)


def _poster_has_event_time(event: dict, poster_text: str) -> bool:
    wanted = event.get("time")
    return bool(wanted and any(f"{int(hour):02d}:{minute}" == wanted
                               for hour, minute in _POSTER_TIME.findall(poster_text)))


_POSTER_DAY_HEADING = re.compile(
    r"(?m)^[ \t]*(\d{1,2})[./](\d{2})[.]?(?=[ \t\n]|$)"
)


def _poster_schedule_conflicts(event: dict, text: str) -> bool:
    """Ищем исполнителя и время вместе внутри датированного блока афиши."""
    headings = list(_POSTER_DAY_HEADING.finditer(text))
    if len(headings) < 2:
        return False
    try:
        event_day = date.fromisoformat(event.get("date") or "")
    except ValueError:
        return False
    # Для подтверждения конфликта на плакате должны быть обе даты и только
    # один блок с данным исполнителем и временем.
    days = [(int(heading[1]), int(heading[2])) for heading in headings]
    wanted = (event_day.day, event_day.month)
    if wanted not in days:
        return False
    matches = set()
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
        block = text[heading.end():end]
        if (_poster_has_event_time(event, block)
                and _poster_artist_overlap(event.get("artist") or "", block)):
            matches.add(days[i])
    return len(matches) == 1 and wanted not in matches


def _poster_announcement(post: dict, image_path: str) -> dict | None:
    """Читаем только отдельную афишу с датой и временем, без переноса чужих данных."""
    url = post.get("url") or ""
    text = post.get("text") or ""
    if (not _TELEGRAM_POST_URL_RE.fullmatch(url) or not post.get("image")
            or _is_cancellation_text(text)
            or re.search(r"фотоотч[её]т|как это было|спасибо всем,? кто", text, re.I)):
        return None
    try:
        path = Path(image_path.lstrip("/"))
        if not path.is_file():
            return None
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    key = json.dumps(["poster-v1", url, digest, text])
    ocr = _cache_read(key, llm=False)
    if not isinstance(ocr, str):
        ocr = _ocr_image_text(image_path).strip()[:3000]
        if ocr:
            _cache_write(key, ocr, llm=False)
    if not ocr or _is_cancellation_text(ocr):
        return None
    days = _poster_dates(ocr)
    likely_music_poster = len(text) < 50 and re.search(
        r"\b(?:концерт|дуэт|трио|оркестр|выступление)\b", ocr, re.I
    ) and any(re.search(rf"\b{month}\b", ocr, re.I) for month in _MONTH_NUMBER)
    if not days or not _POSTER_TIME.search(ocr):
        if likely_music_poster:
            print(f"\n  Проверить анонс: {url}")
        return None
    try:
        published = datetime.fromisoformat(post["date"]).astimezone(MOSCOW_TZ).date()
    except (KeyError, TypeError, ValueError):
        return None
    # Не переносим фотоотчёт с прошедшей датой на следующий год.
    possible = set()
    for year in (published.year, published.year + 1):
        for day, month in days:
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if 0 <= (candidate - published).days <= 180 and candidate.isoformat() >= moscow_today():
                possible.add(candidate.isoformat())
    if not possible:
        if likely_music_poster and len(days) == 1 and next(iter(days))[1] == published.month:
            # На стилизованной афише OCR может прочитать неверное число.
            print(f"\n  Проверить анонс: {url}")
        return None
    # Для неоднозначной даты не угадываем связи внутри общей афиши.
    print(f"\n  Проверить анонс: {url}")
    if len(days) != 1:
        return None
    return {**post, "_poster_hash": digest, "_ocr": ocr, "_possible_dates": possible,
            "text": f"{text}\nТекст на афише (возможны ошибки распознавания):\n{ocr}"}


def _extract_poster_events(post: dict, channel: dict, image_path: str) -> list[dict]:
    """Результат сверяется с афишей. Недостающие сведения нельзя заполнять именем канала."""
    ocr = post["_ocr"]
    result = []
    for event in extract_events_single(post, channel, image_path):
        venue = event.get("venue") or ""
        if not (isinstance(event.get("date"), str) and event["date"] in post["_possible_dates"]
                and _poster_has_event_time(event, ocr)
                and _poster_artist_overlap(str(event.get("artist") or ""), ocr)
                and not is_placeholder_title(event.get("artist"))
                and venue and (venue != channel["title"] or _normalize(venue) in _normalize(ocr))
                and resolve_city(event, channel, ocr) != "Крым"):
            continue
        result.append(event)
    return result


def _assign_event_images(events: list[dict], local_images: list[str], *, multi_image_post: bool, weekly: bool = False) -> None:
    """Сопоставляет афиши по напечатанным дате и исполнителю, без угадывания по порядку."""
    if not events:
        return
    if not multi_image_post or (len(events) == 1 and not weekly):
        for event in events:
            event["image"] = local_images[0] if local_images else None
            event["images"] = list(local_images) if len(local_images) > 1 else None
        return

    matched: dict[int, list[str]] = {index: [] for index in range(len(events))}
    for image_path in local_images:
        poster_text = _ocr_image_text(image_path)
        poster_dates = _poster_dates(poster_text)
        # Общая обложка с диапазоном дат не является афишей отдельного концерта.
        if len(poster_dates) != 1:
            continue
        claims = []
        for index, event in enumerate(events):
            try:
                event_day = date.fromisoformat(event["date"])
            except (KeyError, TypeError, ValueError):
                continue
            if (event_day.day, event_day.month) != next(iter(poster_dates)):
                continue
            if (_poster_artist_overlap(event.get("artist") or "", poster_text)
                    or (_poster_has_event_time(event, poster_text)
                        and _MUSIC_SCHEDULE_CUE.search(poster_text))):
                claims.append(index)
        if len(claims) == 1:
            matched[claims[0]].append(image_path)

    for index, event in enumerate(events):
        images = matched[index]
        event["image"] = images[0] if images else None
        event["images"] = images if len(images) > 1 else None


def process_channels(channels, all_events, get_posts_fn, days_back: int = DAYS_BACK,
                     source_stats: dict = None, source_updates: dict = None, *, kind="channels"):
    for channel in channels:
        label = channel.get("username") or channel.get("domain") or str(channel.get("chat_id"))
        key = source_key(kind, label)
        channel_start = len(all_events)
        if source_stats is not None:
            source_stats[key] = {
                "channel": label, "title": channel["title"], "posts": 0, "extracted": 0, "urls": set(),
            }
        print(f"\nЧитаю {key} ({channel['title']})...")
        try:
            posts = get_posts_fn(channel)
            print(f"  Постов за {days_back} дней: {len(posts)}")
            if source_stats is not None:
                source_stats[key]["posts"] = len(posts)
        except Exception as e:
            print(f"  Ошибка: {e}")
            continue

        if not posts:
            print(f"  Найдено событий: 0          ")
            continue

        explicit_urls = {post["url"] for post in posts
                         if channel.get("type") == "venue" and post.get("url")
                         and _explicit_future_concert(post)}
        for url in sorted(explicit_urls):
            print(f"  Проверить анонс: {url}")
        schedule_sections = {
            post["url"]: _schedule_music_sections(post)
            for post in posts if channel.get("type") == "venue" and post.get("url")
        }
        # Даже если остался всего один будущий концерт, у соседних дней
        # в той же программе другие артисты, время и изображения.
        weekly_urls = {
            post["url"] for post in posts if post.get("url") in schedule_sections
            and len(_SCHEDULE_LINE.findall(post.get("text") or "")) > 1
            and _schedule_music_sections(post, today=_post_date_str(post))
        }
        for url, sections in schedule_sections.items():
            for section in sections:
                print(f"  Проверить программу: {url} {section['date']} {section['time']}")

        if source_updates is not None:
            for post in posts:
                if post.get("url"):
                    source_updates[post["url"]] = {
                        "cancelled": _is_cancellation_text(post.get("text", "")),
                    }
                    if post["url"] in weekly_urls:
                        source_updates[post["url"]]["weekly_schedule"] = True

        # Разделяем: multi-image (отдельно) и single-image (батчим)
        multi_posts = [p for p in posts if p.get("images") and len(p["images"]) > 1]
        single_posts = [p for p in posts if not p.get("images") or len(p.get("images") or []) <= 1]

        channel_events = 0

        # Multi-image — отдельный вызов на каждый пост
        for post in multi_posts:
            post_url = post.get("url") or ""
            print(f"  Multi-image: {post_url} ({len(post['images'])} картинок)...", end="")

            local = []
            for u in post["images"]:
                p = download_image(u)
                if p:
                    local.append(p)

            if not local:
                print(" нет картинок; разбираю текст", end="")

            sections = schedule_sections.get(post_url, [])
            # Для подробной недельной программы каждый раздел читается отдельно:
            # модель не смешивает цену и описание соседних концертов.
            events = [] if post_url in weekly_urls else extract_events_multi(post, channel, local)
            events = _recover_schedule_events(
                post, channel, events, sections,
                local[0] if local else "",
            )
            _apply_weekday_schedule_times(post, events)
            print(f" +{len(events)}")

            _assign_event_images(events, local, multi_image_post=True, weekly=post_url in weekly_urls)
            for event in events:
                if post_url in weekly_urls and local and not event.get("image"):
                    print(f"  Не сопоставлен постер: {post_url} {event.get('date')} {event.get('artist')}")
                event["source_channel"] = label
                event["source_city"] = resolve_city(event, channel, post.get("text") or "")
                event.pop("city", None)
                if not event.get("venue"):
                    event["venue"] = channel["title"]
                event["post_date"] = post["date"]
                fix_event_year(event, post["date"])

                event.pop("image_indices", None)
                event.pop("image_index", None)
                event["source_url"] = post_url
                apply_source_corrections(event)
                _verify_music_excerpt(event, post)
                all_events.append(event)
                channel_events += 1

        # Single-image — батчим
        batches = [single_posts[i:i + BATCH_SIZE] for i in range(0, len(single_posts), BATCH_SIZE)]
        if batches:
            images_map = _download_all_images(single_posts)

            for bi, batch in enumerate(batches):
                print(f"  Батч {bi + 1}/{len(batches)} ({len(batch)} постов)...", end="")

                # Афиши с короткой подписью читаются отдельно, чтобы не смешать их в батче.
                posters = {}
                ordinary = []
                for post in batch:
                    url = post.get("url") or ""
                    if url in weekly_urls:
                        continue
                    local = images_map.get(url, [])
                    if local and len(post.get("text") or "") < 50 and url not in explicit_urls:
                        posters[url] = _poster_announcement(post, local[0])
                    if not posters.get(url) and post.get("text"):
                        ordinary.append(post)
                batch_result = extract_events_batch(ordinary, channel) if ordinary else {}

                for post in batch:
                    post_url = post.get("url") or ""
                    sections = schedule_sections.get(post_url, [])
                    events = [] if post_url in weekly_urls else batch_result.get(post_url, [])
                    local_images = images_map.get(post_url, [])
                    if (not events and local_images and not sections and post_url not in weekly_urls
                            and post_url not in posters and post_url not in explicit_urls):
                        posters[post_url] = _poster_announcement(post, local_images[0])
                    poster = posters.get(post_url)
                    if poster and not events:
                        events = _extract_poster_events(poster, channel, local_images[0])
                        for event in events:
                            event["_poster_extracted"] = True
                        if events:
                            post = poster
                    if not events and post_url in explicit_urls and post_url not in weekly_urls:
                        # Батч может пропустить отдельный короткий анонс.
                        # Повторяем только очевидные будущие концерты отдельно.
                        events = extract_events_single(
                            post, channel, local_images[0] if local_images else ""
                        )
                        print(f"  Повторная проверка {post_url}: {len(events)} событий")
                    events = _recover_schedule_events(
                        post, channel, events, sections,
                        local_images[0] if local_images else "",
                    )
                    _apply_weekday_schedule_times(post, events)
                    poster_text = ""
                    if (events and len(local_images) == 1 and channel.get("type") == "venue"
                            and post_url.startswith("https://vk.com/wall")):
                        poster_text = _ocr_image_text(local_images[0])
                    _assign_event_images(events, local_images, multi_image_post=False)

                    for event in events:
                        event["source_channel"] = label
                        event["source_city"] = resolve_city(event, channel, post.get("text") or "")
                        event.pop("city", None)
                        if not event.get("venue"):
                            event["venue"] = channel["title"]
                        event["post_date"] = post["date"]
                        fix_event_year(event, post["date"])

                        event["source_url"] = post_url
                        apply_source_corrections(event)
                        if poster_text and _poster_schedule_conflicts(event, poster_text):
                            print(f"\n  Дата расходится с афишей: {post_url} {event['date']}")
                            continue
                        _verify_music_excerpt(event, post)
                        all_events.append(event)
                        channel_events += 1

                print(f" +{len([e for p in batch for e in batch_result.get(p.get('url', ''), [])])}")

        print(f"  Найдено событий: {channel_events}          ")
        if source_stats is not None:
            source_stats[key]["extracted"] = channel_events
            source_stats[key]["urls"] = {
                event.get("source_url") for event in all_events[channel_start:]
                if event.get("source_url")
            }


def _print_source_report(source_stats: dict, candidates: list[dict], accepted: list[dict]) -> None:
    """Печатает эффективность каждого источника за текущий запуск."""
    print("\n=== Отчёт по источникам ===")
    accepted_ids = {id(event) for event in accepted}
    for label, stats in source_stats.items():
        urls = stats.get("urls", set())
        relevant = [event for event in candidates
                    if event.get("source_channel") == stats.get("channel", label) and event.get("source_url") in urls]
        passed = sum(id(event) in accepted_ids for event in relevant)
        rejected = Counter(
            reason for event in relevant
            if id(event) not in accepted_ids
            for reason in [_event_validation_reason(event)]
            if reason
        )
        rejected_text = ", ".join(
            f"{_VALIDATION_LABELS[reason]}: {count}" for reason, count in rejected.items()
        ) or "0"
        merged_away = max(0, stats["extracted"] - len(relevant))
        print(f"{label} ({stats['title']}): постов {stats['posts']}, "
              f"извлечено {stats['extracted']}, прошло {passed}, "
              f"склеено дублей {merged_away}, отклонено {rejected_text}")


def _print_dry_run_report(existing: list[dict], candidate: list[dict]) -> None:
    """Печатает краткий diff без записи events.json."""
    old_by_id = {e.get("id"): e for e in existing if e.get("id")}
    new_by_id = {e.get("id"): e for e in candidate if e.get("id")}
    added = [e for eid, e in new_by_id.items() if eid not in old_by_id]
    removed = [e for eid, e in old_by_id.items() if eid not in new_by_id]
    tracked = ("date", "time", "artist", "venue", "price", "source_city", "source_url")
    updated = [
        e for eid, e in new_by_id.items()
        if eid in old_by_id and any(e.get(f) != old_by_id[eid].get(f) for f in tracked)
    ]

    print("\n=== DRY RUN: events.json не изменён ===")
    print(f"Было: {len(existing)} | Станет: {len(candidate)} | "
          f"Добавить: {len(added)} | Обновить: {len(updated)} | Убрать/склеить: {len(removed)}")
    undated = [e for e in candidate if not e.get("date")]
    long_lineups = [e for e in candidate if len(e.get("artist") or "") > 180]
    print(f"Диагностика: без даты: {len(undated)} | "
          f"состав длиннее 180 символов: {len(long_lineups)}")
    for label, records in (("ADD", added), ("UPDATE", updated), ("REMOVE/MERGE", removed)):
        for e in records:
            print(f"  {label}: {e.get('date') or 'без даты'} | "
                  f"{e.get('artist') or 'без артиста'} | "
                  f"{e.get('venue') or 'без площадки'} | {e.get('source_city') or ''}")


def _verify_music_excerpt(event: dict, post: dict) -> None:
    """Never use an entire multi-event post as proof for one event."""
    excerpt = event.pop("source_excerpt", None)
    if isinstance(excerpt, str) and 0 < len(excerpt) <= 600 and excerpt in (post.get("text") or ""):
        event["_live_music_source_excerpt"] = excerpt


def filter_new_live_music(candidates: list[dict], existing: list[dict]) -> tuple[list[dict], list[dict]]:
    """Admission only: existing catalogue rows are not reclassified or changed.

    Run BEFORE deduplication/reconciliation, so a rejected new programme cannot
    be merged into a real concert. A re-extraction of a legacy programme cannot
    remove it either. A shared source URL alone does not grant an exemption.
    """
    accepted, held = [], []
    known_urls = {event.get("source_url") for event in existing}
    for candidate in candidates:
        if candidate.get("_poster_extracted") and candidate.get("source_url") in known_urls:
            # Распознанный текст не заменяет уже проверенную карточку.
            continue
        decision = classify_event(candidate)
        clean = {key: value for key, value in candidate.items()
                 if key not in {"_live_music_source_excerpt", "source_excerpt", "_poster_extracted"}}
        if decision.action == "publish":
            accepted.append(clean)
            continue
        if any(_events_are_duplicates(candidate, old) for old in existing):
            # Leave the old row in existing; do not replace/enrich it with a
            # rejected re-extraction. Other dates/programmes still get checked.
            continue
        held.append({"policy_version": POLICY_VERSION, "decision": decision.action,
                     "reason": decision.reason, "evidence": decision.evidence,
                     "event": clean})
    return accepted, held


def retain_existing_events(existing: list[dict], candidates: list[dict]) -> list[dict]:
    """Admission changes must not remove stored rows, including future events.

    Keep regular source corrections/cancellation flags on rows that survived.
    Restore a row when neither a same-ID candidate for that event nor an
    explicitly reconciled update represents it. A different event can share
    the same legacy ID, so ID presence alone is insufficient.
    """
    retained = list(candidates)
    for old in existing:
        event_id = old.get("id")
        if not event_id:
            continue
        represented = any(
            candidate.get("id") == event_id
            and (candidate.get("auto_updated") or _events_are_duplicates(old, candidate))
            for candidate in candidates
        )
        if not represented:
            retained.append(dict(old))
    return retained


_EVENT_ID_DIAGNOSTIC_FIELDS = (
    "id", "date", "time", "artist", "venue", "source_url", "source_channel",
    "source_city", "event_type", "description", "price", "post_date",
)


class EventIdentityConflict(ValueError):
    """An ID collision could not be resolved without risking event loss."""

    def __init__(self, conflicts: list[dict], diagnostic: str):
        super().__init__(f"Неоднозначный конфликт ID событий: {len(conflicts)}; "
                         f"подробности: {diagnostic}")
        self.conflicts = conflicts
        self.diagnostic = diagnostic


def _legacy_event_id(event: dict) -> str:
    key = f"{event.get('source_url', '')}-{event.get('date', '')}-{event.get('artist', '')}"
    return hashlib.md5(key.encode()).hexdigest()[:8]


def _event_identity_fingerprint(event: dict) -> str:
    """Stable alternate identity from normalized distinguishing event facts."""
    fields = {
        "source_url": (event.get("source_url") or "").strip(),
        "date": (event.get("date") or "").strip(),
        "artist": _normalize(event.get("artist") or ""),
        "time": _normalize(event.get("time") or ""),
        "venue": _normalize_venue(event.get("venue") or ""),
    }
    payload = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _event_conflict_facts(event: dict) -> dict:
    facts = {}
    for field in _EVENT_ID_DIAGNOSTIC_FIELDS:
        value = event.get(field)
        if isinstance(value, str):
            value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)[:500]
        facts[field] = value
    return facts


def _events_same_physical_event(left: dict, right: dict) -> bool:
    if _events_are_duplicates(left, right):
        return True
    # В карточке билетов название программы может заменить имя исполнителя.
    # Требуем взаимного подтверждения обоих названий в описаниях.
    if not all(left.get(key) and left[key] == right.get(key)
               for key in ("source_url", "date", "time", "source_city", "event_type")):
        return False
    for row, other in ((left, right), (right, left)):
        name = _normalize(row.get("artist") or "")
        description = _normalize(other.get("description") or "")
        if len(name) < 6 or is_generic_artist(row):
            return False
        if f" {name} " in f" {description} ":
            continue
        # «Крымский ... оркестр» → «Крымского ... оркестра».
        words = name.split()
        if len(words) < 3 or not name.endswith(" оркестр"):
            return False
        genitive = " ".join(re.sub(r"ский$", "ского", word) for word in words) + "а"
        if f" {genitive} " not in f" {description} ":
            return False
    return True


def _events_are_distinct_sessions(left: dict, right: dict) -> bool:
    """Only explicit, incompatible times prove separate sessions."""
    left_time = _normalize(left.get("time") or "")
    right_time = _normalize(right.get("time") or "")
    return bool(left_time and right_time and left_time != right_time)


def _write_event_id_diagnostic(conflicts: list[dict], path: str | None = None) -> str:
    """Write bounded, sanitized conflict facts; provider payloads are excluded."""
    path = path or os.path.join(CACHE_DIR, "event_id_conflicts.json")
    payload = {
        "version": 1,
        "conflict_count": len(conflicts),
        "conflicts": [
            {**conflict, "events": conflict.get("events", [])[:10]}
            for conflict in conflicts[:20]
        ],
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(target)


def finalize_event_ids(events: list[dict], existing: list[dict] | None = None,
                       stage: str = "pre-write", diagnostic_path: str | None = None,
                       *, isolate_conflicts: bool = False) -> list[dict]:
    """Assign stable IDs and fail closed on unresolved collisions.

    Existing IDs are immutable. Same-physical-event rows are consolidated by
    the normal duplicate contract; different sessions keep both rows and get
    a SHA-256-derived alternate ID. Other collisions raise by default.
    Daily imports isolate them and retain the last unambiguous published row.
    """
    existing = existing or []
    existing_by_id: dict[str, list[dict]] = {}
    for event in existing:
        if event.get("id"):
            existing_by_id.setdefault(str(event["id"]), []).append(event)
    result = [dict(event) for event in events]
    for event in result:
        if not event.get("id"):
            event["id"] = _legacy_event_id(event)

    grouped: dict[str, list[int]] = {}
    for index, event in enumerate(result):
        if event.get("id"):
            grouped.setdefault(str(event["id"]), []).append(index)

    remove_indices: set[int] = set()
    conflicts: list[dict] = []
    for event_id, indices in grouped.items():
        if len(indices) < 2:
            continue
        # Consolidate only when all rows are pairwise duplicates under the
        # same existing conservative contract used by parser deduplication.
        rows = [result[index] for index in indices]
        all_same = all(_events_same_physical_event(rows[i], rows[j])
                       for i in range(len(rows)) for j in range(i + 1, len(rows)))
        if all_same:
            # Prefer the actual archive row if present, preserving its exact ID
            # and published facts; merge only through the existing helper.
            archived_positions = [i for i, row in enumerate(rows)
                                  if any(_events_same_physical_event(row, old)
                                         for old in existing_by_id.get(event_id, []))]
            if archived_positions:
                keep_local = next((i for i in archived_positions
                                   if rows[i] in existing_by_id[event_id]), archived_positions[0])
                archive = rows[keep_local]
                merged = _merge_events(rows)
                merged.update(archive)
                result[indices[keep_local]] = merged
            else:
                result[indices[0]] = _merge_events(rows)
            remove_indices.update(indices[1:] if not archived_positions
                                  else [indices[i] for i in range(len(indices))
                                        if i != keep_local])
            continue

        # Preserve an already-published ID; only a row without that immutable
        # identity may receive the alternate. Two distinct archived rows with
        # the same ID cannot be repaired without changing a published URL.
        archived = [i for i in indices
                    if any(_events_same_physical_event(result[i], old)
                           for old in existing_by_id.get(event_id, []))]
        if len(archived) > 1:
            classification = "ambiguous"
        else:
            distinct = all(_events_are_distinct_sessions(result[i], result[j])
                           for pos, i in enumerate(indices) for j in indices[pos + 1:])
            archive_unresolved = bool(existing_by_id.get(event_id)) and not archived
            classification = (
                "ambiguous" if archive_unresolved else
                "distinct_sessions" if distinct else "ambiguous"
            )

        if classification == "distinct_sessions" and len(archived) <= 1:
            keep_index = archived[0] if archived else min(
                indices, key=lambda index: _event_identity_fingerprint(result[index])
            )
            fingerprints: set[str] = set()
            for index in indices:
                if index == keep_index:
                    continue
                event = result[index]
                fingerprint = _event_identity_fingerprint(event)
                if fingerprint in fingerprints:
                    classification = "ambiguous"
                    break
                fingerprints.add(fingerprint)
                event["id"] = f"{_legacy_event_id(event)}-{fingerprint[:12]}"
            if classification == "distinct_sessions":
                continue

        conflicts.append({
            "stage": stage,
            "classification": classification,
            "id": event_id,
            "events": [_event_conflict_facts(result[index]) for index in indices],
        })

    if remove_indices:
        result = [event for index, event in enumerate(result) if index not in remove_indices]

    # Detect true 8-character hash collisions and alternate-ID collisions too.
    by_final_id: dict[str, list[dict]] = {}
    for event in result:
        if event.get("id"):
            by_final_id.setdefault(str(event["id"]), []).append(event)
    for event_id, rows in by_final_id.items():
        if len(rows) > 1 and not any(item["id"] == event_id for item in conflicts):
            conflicts.append({
                "stage": stage,
                "classification": "ambiguous_hash_collision",
                "id": event_id,
                "events": [_event_conflict_facts(row) for row in rows],
            })

    if conflicts:
        diagnostic = _write_event_id_diagnostic(conflicts, diagnostic_path)
        if not isolate_conflicts:
            raise EventIdentityConflict(conflicts, diagnostic)
        blocked = {item["id"] for item in conflicts}
        result = [row for row in result if str(row.get("id")) not in blocked]
        for event_id in sorted(blocked):
            published = existing_by_id.get(event_id, [])
            if len(published) == 1:
                result.append(dict(published[0]))
        print(f"::warning::Пропущены изменения для {len(blocked)} конфликтных ID. "
              f"Подробности в live-music-report ({diagnostic})")
    return result


def _write_live_music_report(held: list[dict], dry_run: bool) -> None:
    counts = Counter(item["decision"] for item in held)
    print(f"Живая музыка (только новые): исключено {counts['ignore']}, "
          f"требует сверки {counts['review']}")
    for item in held:
        event = item["event"]
        print(f"  live-music {item['decision']}/{item['reason']}: "
              f"{event.get('date')} | {event.get('artist')} | {event.get('source_url')}")
    if not dry_run:
        report = Path(CACHE_DIR) / "live_music_report.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps({"policy_version": POLICY_VERSION, "candidates": held},
                                     ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(days_back: int = DAYS_BACK, dry_run: bool = False):
    from scripts import make_event_cover as event_posters
    global PERSIST_IMAGES
    previous_persist_images = PERSIST_IMAGES
    PERSIST_IMAGES = not dry_run
    tg_channels, max_channels, vk_channels, ig_channels = load_channels()

    all_events = []
    source_stats = {}
    source_updates = {}

    process_channels(tg_channels, all_events, lambda ch: fetch_posts(ch["username"], days_back),
                     days_back, source_stats, source_updates)

    max_token = os.environ.get("MAX_BOT_TOKEN", "")
    active_max = [c for c in max_channels if c.get("chat_id")]
    if active_max and max_token:
        process_channels(
            active_max, all_events, lambda ch: fetch_max_posts(ch["chat_id"], max_token, days_back),
            days_back, source_stats, source_updates, kind="max_channels"
        )
    elif active_max:
        print("\nMax-каналы настроены, но MAX_BOT_TOKEN не задан — пропускаю.")

    vk_token = os.environ.get("VK_SERVICE_TOKEN", "")
    if vk_channels and vk_token:
        process_channels(
            vk_channels, all_events, lambda ch: fetch_vk_posts(ch["domain"], vk_token, days_back),
            days_back, source_stats, source_updates, kind="vk_channels"
        )
    elif vk_channels:
        print("\nVK-каналы настроены, но VK_SERVICE_TOKEN не задан — пропускаю.")

    ig_user = os.environ.get("IG_USERNAME", "")
    ig_pass = os.environ.get("IG_PASSWORD", "")
    ig_proxy = os.environ.get("IG_PROXY", "")
    if ig_channels and ig_user and ig_pass:
        print("\nInstagram — пропускаю (долго и нестабильно)")
        # process_channels(
        #     ig_channels, all_events, lambda ch: fetch_instagram_posts_wrapper(ch["username"], days_back)
        # )
    elif ig_channels:
        print("\nInstagram-каналы настроены, но IG_USERNAME / IG_PASSWORD не заданы — пропускаю.")

    process_yandex_afisha(all_events, source_stats, source_updates)

    process_afisha_ru(all_events, source_stats, source_updates)
    process_afisha_goroda(all_events, source_stats, source_updates)

    for event in all_events:
        apply_verified_venue_city(event)

    invalid_dates = _sanitize_event_dates(all_events)
    if invalid_dates:
        print(f"Очищено некорректных дат: {invalid_dates}")

    # Перераспределяем картинки: скачиваем все из постов и назначаем разным событиям
    img_updated = 0 if dry_run else _redistribute_images(all_events)
    if img_updated:
        print(f"Картинки обновлены: {img_updated} событий")

    before = len(all_events)
    normalized_times, invalid_times = _sanitize_event_times(all_events)
    if normalized_times or invalid_times:
        print(f"Время: нормализовано {normalized_times}, очищено {invalid_times}")
    existing = []
    if os.path.exists(OUTPUT_FILE):
        try:
            with open(OUTPUT_FILE, encoding="utf-8") as f:
                existing = json.load(f)
        except (json.JSONDecodeError, OSError):
            existing = []
    if not dry_run:
        event_posters.clear_generated(existing, moscow_today(), IMAGES_DIR)
    existing_before_cleanup = [dict(e) for e in existing]
    process_denys_karlov(existing, source_stats)
    process_krim_gf(existing, all_events, source_stats, same_event=_events_are_duplicates)
    process_sckii(existing, all_events, source_stats, source_updates, download_image)
    process_sevastopol_venues(existing, all_events, source_stats, download_image,
                              same_event=_events_are_duplicates)
    process_kassa24(existing, all_events, source_stats, same_event=_events_are_duplicates,
                    same_venue=_same_curated_venue)
    all_events, music_held = filter_new_live_music(all_events, existing_before_cleanup)
    before = len(all_events)
    all_events = deduplicate_events(all_events)
    after = len(all_events)
    print(f"\nДедупликация: {before} → {after} событий (убрано дублей: {before - after})")
    old_invalid_dates = _sanitize_event_dates(existing)
    old_normalized_times, old_invalid_times = _sanitize_event_times(existing)
    if old_invalid_dates or old_normalized_times or old_invalid_times:
        print(f"Архив очищен: дат {old_invalid_dates}, "
              f"времён нормализовано {old_normalized_times}, очищено {old_invalid_times}")

    # Обычный проход читает лишь несколько последних дней. Дополнительно
    # перепроверяем ограниченную порцию уже опубликованных будущих анонсов,
    # чтобы заметить правки и отмены старых постов.
    refreshed = recheck_published_telegram_sources(existing, tg_channels, source_updates)
    refreshed, refreshed_held = filter_new_live_music(refreshed, existing_before_cleanup)
    all_events.extend(refreshed)
    _write_live_music_report(music_held + refreshed_held, dry_run)
    existing, all_events = reconcile_source_updates(existing, all_events, source_updates)

    missing_posters = _drop_unpublished_image_links(existing + all_events)
    if missing_posters:
        print(f"Убрано недоступных постеров: {missing_posters}")

    # Не фильтруем только по URL: один пост/страница может содержать
    # несколько дат. deduplicate_events склеит повторно полученные
    # карточки, но сохранит новые даты того же URL.
    past_found = len(all_events)
    all_events = discard_past_events(all_events)
    past_found -= len(all_events)
    if past_found:
        print(f"Отброшено новых прошедших событий: {past_found}")

    from event_edits import apply_overrides
    editorial_redirects = {row["old"]: row["target"] for row in MERGED_SESSIONS}
    merged_raw = apply_overrides(existing + all_events, redirects=editorial_redirects)

    before2 = len(merged_raw)
    merged = deduplicate_events(merged_raw)
    after2 = len(merged)
    if before2 != after2:
        print(f"Дедупликация с архивом: {before2} → {after2} (убрано: {before2 - after2})")

    existing_ids = {e.get("id") for e in existing if e.get("id")}
    new_count = sum(1 for e in merged if not e.get("id") or e.get("id") not in existing_ids)
    print(f"Новых событий: {new_count}, уже было: {len(existing)}, итого: {len(merged)}")

    # Назначаем стабильный id (сохраняем существующий, генерируем для новых)
    for e in merged:
        if not e.get("id"):
            key = f"{e.get('source_url','')}-{e.get('date','')}-{e.get('artist','')}"
            e["id"] = hashlib.md5(key.encode()).hexdigest()[:8]

    # Убираем события-призраки: одинаковое описание + общий артист (афиши без деталей)
    ghost_before = len(merged)
    ghost_artists = {"живой звук", "музыкальный вечер", "концерт", "живой концерт"}
    by_source: dict[str, list] = {}
    for i, e in enumerate(merged):
        by_source.setdefault(e.get("source_url") or "", []).append(i)
    keep = set(range(len(merged)))
    for url, indices in by_source.items():
        if len(indices) < 2 or not url:
            continue
        descs = {merged[i].get("description", "") for i in indices}
        if len(descs) == 1:
            artists = {_normalize(merged[i].get("artist") or "") for i in indices}
            if artists & ghost_artists:
                print(f"  призрак: {url} — {list(artists)}")
                for i in indices:
                    keep.discard(i)
    merged = [e for i, e in enumerate(merged) if i in keep]
    ghost_removed = ghost_before - len(merged)
    if ghost_removed:
        print(f"Убрано событий-призраков: {ghost_removed}")

    # Чистим артистов: убираем дубли где одно имя — часть другого, оставляем самое короткое
    for e in merged:
        # LLM иногда возвращает строку "null" вместо None
        artist = e.get("artist")
        artist = _to_scalar(artist)
        if isinstance(artist, str) and artist.strip().lower() in ("null", "none", "undefined"):
            artist = None
        if artist is None:
            e["artist"] = None
            continue
        parts = _artist_parts(artist)
        # группируем по bare-ключу, выбираем самое короткое имя
        by_bare: dict[str, list[str]] = {}
        for name in parts:
            bare = _bare_artist_key(name)
            if bare:
                by_bare.setdefault(bare, []).append(name)
        cleaned = []
        seen_bare = set()
        for bare in sorted(by_bare, key=len):
            candidates = by_bare[bare]
            # выбираем самое короткое имя (без «, лишнего)
            best = min(candidates, key=lambda n: len(n))
            # проверяем, не является ли это имя частью уже выбранного
            is_sub = False
            for other in cleaned[:]:
                obare = _bare_artist_key(other)
                if bare in obare or obare in bare:
                    if len(bare) < len(obare):
                        cleaned.remove(other)
                    else:
                        is_sub = True
                    break
            if not is_sub:
                cleaned.append(best)
        e["artist"] = ", ".join(cleaned) if cleaned else None
        e["artist"] = _to_scalar(e["artist"])

    # Проставляем жанр и артиста там, где их ещё нет
    genre_added = 0
    artist_extracted = 0
    artist_fallback = 0
    for e in merged:
        # Фолбэк артиста из описания
        if not e.get("artist"):
            extracted = _extract_artist_from_description(e.get("description") or "")
            if extracted:
                # Извлечено из кавычек/паттерна — это попытка настоящего имени,
                # а не плейсхолдер, флаг generic не ставим.
                e["artist"] = extracted
                artist_extracted += 1
            else:
                # Фолбэк по типу события
                fb = _fallback_artist(e)
                if fb:
                    e["artist"] = fb
                    e["artist_is_generic"] = fb in _GENERIC_ARTIST_LITERALS
                    artist_fallback += 1
        # Жанр
        if not e.get("genre"):
            g = detect_genre(e)
            if g:
                e["genre"] = g
                genre_added += 1
    if artist_extracted:
        print(f"Артист извлечён из описания: {artist_extracted} событий")
    if artist_fallback:
        print(f"Артист-фолбэк по типу: {artist_fallback} событий")
    if genre_added:
        print(f"Жанр определён автоматически: {genre_added} событий")

    before_validation = len(merged)
    validation_candidates = list(merged)
    merged, rejected = validate_events(merged)
    accepted_count = len(merged)
    restored_count = sum(
        1 for old in existing_before_cleanup
        if old.get("id") and (
            not any(
                candidate.get("id") == old.get("id")
                and (candidate.get("auto_updated") or _events_are_duplicates(old, candidate))
                for candidate in merged
            )
            or (old.get("date") or "") < moscow_today()
            and any(candidate.get("id") == old.get("id") and candidate != old
                    for candidate in merged)
        )
    )
    # Защита ставится после всех эвристик и проверки: ни дедупликация, ни
    # очистка артистов не могут переписать архивные карточки.
    merged = preserve_past_events(existing_before_cleanup, merged)
    merged = retain_existing_events(existing_before_cleanup, merged)
    # Стоп-лист артистов действует и на уже сохранённые карточки: архив
    # возвращается после проверки, поэтому исключение применяем ещё раз.
    merged, removed_excluded_artists = drop_excluded_artists(merged)
    if removed_excluded_artists:
        print("Убрано карточек исключённых артистов: "
              f"{len(removed_excluded_artists)} "
              f"({', '.join(sorted({str(e.get('artist')) for e in removed_excluded_artists}))})")
    merged = finalize_event_ids(
        merged, existing=existing_before_cleanup, stage="after-archive-restoration",
        isolate_conflicts=True,
    )

    _print_validation_report(before_validation, accepted_count, rejected, restored_count)
    apply_overrides(merged, redirects=editorial_redirects)
    merged, _ = drop_excluded_artists(merged)
    prepare_descriptions(merged)
    _print_source_report(source_stats, validation_candidates, merged)

    if dry_run:
        _print_dry_run_report(existing_before_cleanup, merged)
        PERSIST_IMAGES = previous_persist_images
        return merged

    event_posters.fill_missing(merged, moscow_today(), IMAGES_DIR)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)

    print(f"Готово. Сохранено в {OUTPUT_FILE}")
    PERSIST_IMAGES = previous_persist_images


if __name__ == "__main__":
    from scripts import make_event_cover as event_posters
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=None, help="Глубина парсинга в днях (по умолчанию: DAYS_BACK)")
    parser.add_argument("--dry-run", action="store_true", help="Показать diff, не записывая events.json")
    parser.add_argument("--validate-existing", action="store_true",
                        help="Проверить и очистить текущий events.json без загрузки источников")
    args = parser.parse_args()
    if args.validate_existing:
        with open(OUTPUT_FILE, encoding="utf-8") as f:
            current = json.load(f)
        event_posters.clear_generated(current, moscow_today(), IMAGES_DIR)
        _sanitize_event_dates(current)
        _sanitize_event_times(current)
        missing_posters = _drop_unpublished_image_links(current)
        if missing_posters:
            print(f"Убрано недоступных постеров: {missing_posters}")
        deduplicated = deduplicate_events(current)
        if len(deduplicated) != len(current):
            print(f"Дедупликация архива: {len(current)} → {len(deduplicated)} "
                  f"(убрано: {len(current) - len(deduplicated)})")
        valid, rejected = validate_events(deduplicated)

        _print_validation_report(len(current), len(valid), rejected)
        valid = finalize_event_ids(valid, existing=current, stage="validate-existing")
        event_posters.fill_missing(valid, moscow_today(), IMAGES_DIR)
        with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
            json.dump(valid, f, ensure_ascii=False, indent=2)
        raise SystemExit(0)
    days = args.days if args.days else DAYS_BACK
    if args.days:
        print(f"Глубина парсинга: {days} дней")
    main(days_back=days, dry_run=args.dry_run)
