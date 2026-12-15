"""Read-only checks of the artist's yearless calendar; never invents a year."""
from datetime import datetime, timedelta
import hashlib
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
import httpx
from bs4 import BeautifulSoup

URL = "https://denyskarlov.com/"
KEY = "denys_karlov"
MONTHS = {"декабря": 12, "января": 1, "февраля": 2, "марта": 3,
          "апреля": 4, "мая": 5, "июня": 6, "июля": 7, "августа": 8,
          "сентября": 9, "октября": 10, "ноября": 11}
DATE_TIME = re.compile(r"(?<!\d)(\d{1,2})\s+(" + "|".join(MONTHS) +
                       r")(?:\s+(20\d{2})(?:\s*года)?)?\s+в\s+(\d{1,2})[:-](\d{2})", re.I)


def parse_calendar(html):
    soup = BeautifulSoup(html, "html.parser")
    result, seen = [], set()
    for block in soup.select(".t-rec[id]"):
        text = block.get_text(" ", strip=True)
        match = DATE_TIME.search(text)
        if not match:
            continue
        fragment = block["id"]
        if fragment in seen:
            raise ValueError("повтор идентификатора программы")
        seen.add(fragment)
        day, month, year, hour, minute = match.groups()
        day, month, hour, minute = int(day), MONTHS[month.lower()], int(hour), int(minute)
        # Leap-day validation uses a leap year only to validate day/month,
        # not to assign a year to a concert.
        datetime(int(year) if year else 2000, month, day, hour, minute)
        links = [a["href"] for a in block.select("a[href]")
                 if urlsplit(a["href"]).scheme == "https"
                 and urlsplit(a["href"]).hostname == "widget.afisha.yandex.ru"
                 and urlsplit(a["href"]).path.startswith("/w/sessions/")]
        result.append(dict(source_url=URL + "#" + fragment, day=day, month=month,
                           year=int(year) if year else None, time=f"{hour:02}:{minute:02}",
                           ticket_urls=links, cancelled=bool(re.search(
                               r"\b(?:отмен[её]н[аоы]?|отмена|перенес[её]н[аоы]?)\b", text, re.I)),
                           content_sha256=hashlib.sha256(text.encode()).hexdigest()))
    if not result:
        raise ValueError("не найден календарь с датами; проверьте разметку")
    return result


def _urls(event):
    return [event.get("source_url") or "", event.get("ticket_url") or "",
            *(event.get("additional_sources") or [])]


def _official(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.hostname == "denyskarlov.com" and bool(p.fragment)


def check_calendar(html, existing, *, today=None):
    today = today or datetime.now(ZoneInfo("Europe/Moscow")).date()
    latest = today + timedelta(days=90)
    known = [e for e in existing if today.isoformat() <= (e.get("date") or "") <= latest.isoformat()
             and not e.get("cancelled") and e.get("moderation_status") != "rejected"]
    cards = parse_calendar(html)
    window = {((today + timedelta(days=n)).month, (today + timedelta(days=n)).day) for n in range(91)}
    warnings, matched_ids, represented = [], set(), set()
    for card in cards:
        matches = [e for e in known if card["source_url"] in _urls(e)
                   or bool(set(card["ticket_urls"]) & set(_urls(e)))]
        if not matches and ((card["year"] and not today <= datetime(card["year"], card["month"], card["day"]).date() <= latest)
                            or (not card["year"] and (card["month"], card["day"]) not in window)):
            continue
        if len(matches) != 1:
            warnings.append(f'{card["source_url"]} — '
                            + ("несколько сохранённых сеансов; нужна сверка" if matches else
                               "новая программа: год и сеанс требуют подтверждения, автоматической публикации нет"))
            continue
        old = matches[0]
        represented.add(old["id"])
        actual = datetime.fromisoformat(old["date"]).date()
        if (actual.day != card["day"] or actual.month != card["month"]
                or (card["year"] and actual.year != card["year"])
                or (old.get("time") or "") != card["time"] or card["cancelled"]):
            warnings.append(f'{card["source_url"]} — расхождение с {old["id"]}: '
                            f'в базе {old["date"]} {old.get("time")}; '
                            f'в источнике {card["day"]:02}.{card["month"]:02} {card["time"]}'
                            + ("; объявлена отмена/перенос" if card["cancelled"] else ""))
            continue
        matched_ids.add(old["id"])
    for old in known:
        if old["id"] not in represented and any(_official(u) for u in _urls(old)):
            warnings.append(f'{old["id"]} — сохранённая программа отсутствует в календаре артиста; '
                            "исчезновение не считается отменой")
    return dict(cards=cards, matched_ids=sorted(matched_ids), warnings=warnings)


def _get(url):
    response = httpx.get(url, timeout=20, headers={"User-Agent": "MestovNet/1.0"})
    response.raise_for_status()
    return response.text


def process_denys_karlov(existing, source_stats, *, today=None, fetch_html=_get):
    print("Читаю denys_karlov (официальная афиша артиста, контроль известных сеансов)...")
    try:
        result = check_calendar(fetch_html(URL), existing, today=today)
    except (ValueError, httpx.HTTPError) as error:
        print(f"  Ошибка: {error}")
        print(f"  Проверить источник {KEY}: {error}")
        if source_stats is not None:
            source_stats[KEY] = dict(title="Денис Карлов", posts=0, extracted=0, urls=set())
        return [str(error)]
    if source_stats is not None:
        source_stats[KEY] = dict(title="Денис Карлов", posts=len(result["cards"]),
                                extracted=len(result["matched_ids"]),
                                urls={c["source_url"] for c in result["cards"]})
    print(f'  Проверено программ: {len(result["cards"])}, совпало: {len(result["matched_ids"])}')
    for warning in result["warnings"]:
        print(f"  Проверить источник {KEY}: {warning}")
    return result["warnings"]
