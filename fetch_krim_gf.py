"""Крымская государственная филармония. Один запрос на город, без загрузки афиш."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import re
from urllib.parse import unquote, urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import httpx

HOME = "https://krim-gf.ru/"
TITLE = "Крымская государственная филармония"
MAX_PAGES = 16
VENUES = {
    ("Симферополь", "Симферопольское музыкальное училище им. П.И. Чайковского"): "Музыкальное училище им. П.И. Чайковского",
    ("Симферополь", "Зал Дома дворянского собрания"): "Дом дворянского собрания",
    ("Севастополь", 'Ретрокинотеатр "Украина"'): "Ретрокинотеатр",
    ("Евпатория", "Евпаторийский театр им. А.С. Пушкина"): "Театр имени А. С. Пушкина",
}
THEATRE = re.compile(r"\b(?:спектакл|инсценировк|мюзикл|театрализован|(?:музыкальн|детск)\w*\s+(?:сказк|представлен))", re.I)
MUSIC = re.compile(r"\b(?:оркестр|ансамбл|концерт|солист|вокал|хор\b|исполнени|филармонии.{0,70}песен)", re.I)


def _get(url):
    response = httpx.get(url, timeout=10, headers={"User-Agent": "MestovNet/1.0"})
    response.raise_for_status()
    return response.text


def _text(node):
    return " ".join(node.stripped_strings) if node else ""


def _local(url, pattern):
    parsed = urlsplit(urljoin(HOME, url))
    if (parsed.scheme != "https" or parsed.netloc != "krim-gf.ru" or parsed.query or parsed.fragment
            or not re.fullmatch(pattern, unquote(parsed.path))):
        raise ValueError("неверная ссылка на сайте филармонии")
    return parsed.geturl()


def _start(card, schema):
    raw = schema.select('[itemprop="startDate"]')
    match = len(raw) == 1 and re.fullmatch(
        r"(\d{4})-(\d{1,2})-(\d{1,2})T(\d{1,2}):(\d{2})(?::00)?\+0?3:00", raw[0].get("content", ""))
    if not match:
        raise ValueError("нет однозначной даты с годом и московским временем")
    start = datetime(*map(int, match.groups()))
    # У EventON на krim-gf.ru местное время закодировано как UTC без поправки.
    stamp = re.fullmatch(r"(\d{10})-\d{10}", card.get("data-time", ""))
    if not stamp or datetime.fromtimestamp(int(stamp[1]), timezone.utc).replace(tzinfo=None) != start:
        raise ValueError("не совпадают startDate и data-time")
    return start


def _candidate(card, city, now, known):
    schema = card.select_one(".evo_event_schema")
    if not schema:
        raise ValueError("нет схемы EventON")
    start = _start(card, schema)
    if start <= now or start.date() > now.date() + timedelta(days=90):
        return None
    status = schema.select_one('[itemprop="eventStatus"]')
    title = _text(card.select_one(".evcal_event_title"))
    if title and (title[0], title[-1]) in {('"', '"'), ('«', '»')}:
        title = title[1:-1].strip()
    title = re.sub(r"(?<=\w)- +", " — ", title)
    description = _text(card.select_one(".eventon_desc_in"))
    if not title or not description:
        raise ValueError("нет названия или описания")
    text = f"{title} {description}"
    if (not status or status.get("content") != "https://schema.org/EventScheduled"
            or re.search(r"\b(?:отмен[аеё]|перен[её]с[её]н|перенос\b)", text, re.I)):
        raise ValueError("возможная отмена или перенос")
    links = schema.select('a[itemprop="url"][href]')
    if len(links) != 1:
        raise ValueError("неоднозначная ссылка на сеанс")
    url = _local(links[0]["href"], r"/events/[\w-]+/?")
    # Сначала идентифицируем вручную сверенный сеанс. Название программы
    # может отличаться от имени артиста, а в старом адресе КФУ была ошибка.
    old = known.get(unquote(url).rstrip("/"), [])
    if old:
        if (len(old) != 1 or old[0].get("date") != start.date().isoformat()
                or old[0].get("time") != start.strftime("%H:%M") or old[0].get("source_city") != city):
            raise ValueError("изменились сеанс или отделение")
        return {"source_url": url, "_known": True}
    if THEATRE.search(text) or not MUSIC.search(text):
        print(f"  Отложено krim_gf: {city} {start.date()} {title} — сценическая программа или нет признаков концерта")
        return None
    places = schema.select('[itemprop="location"]')
    if len(places) != 1:
        raise ValueError("нет однозначной площадки")
    venue = _text(places[0].select_one('[itemprop="name"]'))
    address = _text(places[0].select_one('[itemprop="streetAddress"]'))
    locality = re.findall(r"\bг(?:ород\b|\.)\s*([^,;]+)", address, re.I)
    if not venue or locality != [city] or (city == "Симферополь" and "розовый зал" in venue.casefold()):
        raise ValueError("требуется сверка города или площадки")
    price = re.search(r"\b(\d+)(?:\s*[-–]\s*(\d+))?\s*(?:руб|₽)", description, re.I)
    if price:
        description = description[price.end():].lstrip(". ") if price.start() < 6 else description
    event = dict(source_url=url, source_channel="krim_gf", source_city=city,
                 date=start.date().isoformat(), time=start.strftime("%H:%M"),
                 artist=title, event_type="концерт", venue=VENUES.get((city, venue), venue),
                 price="–".join(filter(None, price.groups())) + " ₽" if price else None,
                 description=description, needs_review=True,
                 editorial_review="проверить новый сеанс Крымской филармонии")
    tickets = {a["href"] for a in card.select("a[href]")
               if re.fullmatch(r"https://quicktickets\.ru/[\w-]+/s\d+", a["href"])}
    if len(tickets) == 1:
        event["ticket_url"] = tickets.pop()
    return event


def _pages(home, fetch_html, warn):
    current = home.select_one("#kgf-city-list .is-current")
    if not current or not _text(current):
        raise ValueError("не найден текущий город в меню")
    yield _text(current), home
    links = home.select("#kgf-city-list a[href]")
    if not links:
        warn("исчезли ссылки на отделения")
    seen = {_text(current)}
    for link in links:
        city = _text(link)
        if city in seen:
            continue
        if len(seen) >= MAX_PAGES:
            warn("превышен лимит городских страниц")
            break
        seen.add(city)
        try:
            url = _local(link["href"], r"/[а-яё-]+/")
            page = BeautifulSoup(fetch_html(url), "html.parser")
            canonical = page.select_one('link[rel="canonical"][href]')
            if (not canonical or unquote(canonical["href"]) != unquote(url)
                    or not _text(page.title).startswith(city + " - ")):
                raise ValueError("страница не подтверждает название отделения")
            yield city, page
        except (ValueError, httpx.HTTPError) as error:
            warn(f"{city} — {error}")


def process_krim_gf(existing, all_events, source_stats, *, now=None, fetch_html=_get, same_event=None):
    """Проверенные сеансы не отправляем на повторное слияние или обновление."""
    now = now or datetime.now(ZoneInfo("Europe/Moscow"))
    if now.tzinfo:
        now = now.astimezone(ZoneInfo("Europe/Moscow")).replace(tzinfo=None)
    print(f"Читаю krim_gf ({TITLE})...")
    warnings, found = [], []
    known = defaultdict(list)
    for row in existing:
        if row.get("source_url"):
            known[unquote(row["source_url"]).rstrip("/")].append(row)
    count = matched = 0
    try:
        home = BeautifulSoup(fetch_html(HOME), "html.parser")
        for city, page in _pages(home, fetch_html, warnings.append):
            cards = page.select(".eventon_list_event:not(.evo_lightbox_body):not(.no_events)")
            if not cards and not page.select_one(".no_events"):
                warnings.append(f"{city} — отсутствует календарь EventON")
            count += len(cards)
            for card in cards:
                try:
                    candidate = _candidate(card, city, now, known)
                    if candidate:
                        found.append(candidate)
                except ValueError as error:
                    warnings.append(f"{city} №{card.get('data-event_id', '?')} — {error}")
        if not count:
            raise ValueError("ни в одном отделении нет карточек EventON")
    except (ValueError, httpx.HTTPError) as error:
        print(f"  Ошибка: {error}")
        return [str(error)]
    print(f"  Найдено событий: {count}")
    urls = set()
    occurrences = Counter(unquote(e["source_url"]).rstrip("/") for e in found)
    for event in found:
        url = event["source_url"]
        key = unquote(url).rstrip("/")
        if occurrences[key] != 1:
            warnings.append(f"{key} — несколько сеансов или отделений")
        elif event.get("_known"):
            matched += 1
        elif same_event and any(same_event(event, row) for row in existing):
            matched += 1
        else:
            all_events.append(event)
            urls.add(url)
    print(f"  krim_gf: сохранено известных сеансов {matched}")
    for warning in dict.fromkeys(warnings):
        print(f"  Проверить источник krim_gf: {warning}")
    if source_stats is not None:
        source_stats["krim_gf"] = dict(title=TITLE, posts=count, extracted=len(urls), urls=urls)
    return warnings
