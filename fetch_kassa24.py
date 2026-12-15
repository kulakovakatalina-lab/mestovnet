"""Публичный каталог Кассы24: билеты известных сеансов и редакционные кандидаты."""
from collections import defaultdict
from datetime import datetime, timedelta
import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import httpx

from live_music import classify_event

KEY = "kassa24"
TITLE = "Касса24"
HOME = "https://kassa24.ru"
LISTING = HOME + "/event/index/4"
PAGE_SIZE = 21
MAX_PAGES = 12
MAX_DETAILS = 100
MOSCOW = ZoneInfo("Europe/Moscow")
HOST_CITIES = dict(zip(
    "sevastopol simferopol yalta kerch feodosiya evpatoriya bahchisarai alushta sudak saki dzhankoi belogorsk".split(),
    "Севастополь Симферополь Ялта Керчь Феодосия Евпатория Бахчисарай Алушта Судак Саки Джанкой Белогорск".split(),
))
MONTHS = dict(zip("янв фев мар апр май июн июл авг сен окт ноя дек".split(), range(1, 13)))
DATE_MARK = re.compile(r"(?<!\d)([0-3]?\d)\s+(янв\w*|фев\w*|мар\w*|апр\w*|ма[йя]|июн\w*|июл\w*|авг\w*|сен\w*|окт\w*|ноя\w*|дек\w*)(?:\.?\s+(20\d{2})\b)?", re.I)
SCENIC = re.compile(r"\b(?:спектакл|инсценировк|мюзикл|стенд[- ]?ап|театрализован|(?:детск|музыкальн)\w*\s+(?:сказк|представлен)|утренник|цирк)", re.I)
RURAL = re.compile(r"\b(?:р-н|район\w*|сельск\w*|село|с\.|пос[её]лок|пгт\.?|пос\.)\b|\b(?:с|пос|пгт)\.\s+", re.I)


class Held(ValueError):
    """Разметка понятна, но объявление требует сверки."""


def _get_catalog(offset):
    response = httpx.post(HOME + "/ajax/event/index", timeout=10,
                          headers={"Origin": HOME, "Referer": LISTING, "User-Agent": "MestovNet/1.0"},
                          files={k: (None, str(v)) for k, v in
                                 {"limit": PAGE_SIZE, "offset": offset, "category": 4}.items()})
    response.raise_for_status()
    return response.json()


def _get_detail(url):
    response = httpx.get(url, timeout=10, headers={"User-Agent": "MestovNet/1.0"})
    response.raise_for_status()
    return response.text


def _text(node):
    return node.get_text(" ", strip=True) if node else ""


def _norm(text):
    return " ".join(re.findall(r"\w+", (text or "").casefold().replace("ё", "е")))


def _operator_slug(url):
    parts = urlsplit(url or "")
    if parts.scheme != "https" or parts.netloc not in {"kassa24.ru", *(h + ".kassa24.ru" for h in HOST_CITIES)}:
        return None
    if parts.path.rstrip("/") == "/event/view" and parts.netloc == "kassa24.ru":
        query = parse_qs(parts.query)
        values = query.get("path", [])
        return values[0] if len(values) == 1 and re.fullmatch(r"[a-z0-9-]+", values[0]) else None
    match = re.fullmatch(r"/event/([a-z0-9-]+)/?", parts.path)
    return match[1] if match else None


def _date_marks(raw):
    return [(int(m[1]), MONTHS[m[2].lower()[:3].replace("мая", "май")],
             int(m[3]) if m[3] else None) for m in DATE_MARK.finditer(raw)]


def _catalog_rows(fetch_catalog):
    seen, regional = set(), []
    total = None
    for page in range(MAX_PAGES):
        offset = page * PAGE_SIZE
        data = fetch_catalog(offset)
        if not isinstance(data, dict) or data.get("status") != "success" or not isinstance(data.get("response"), str):
            raise ValueError("неожиданный ответ концертного каталога")
        try:
            count, limit, returned = (int(data[key]) for key in ("total", "limit", "offset"))
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("не читается пагинация концертного каталога") from error
        if (count < 0 or count > PAGE_SIZE * MAX_PAGES or limit != PAGE_SIZE or returned != offset
                or (total is not None and total != count)):
            raise ValueError("противоречивая или неполная пагинация концертного каталога")
        total = count
        cards = BeautifulSoup(data["response"], "html.parser").select(".grid-block--event")
        if len(cards) != min(PAGE_SIZE, max(0, total - offset)):
            raise ValueError("число карточек не совпадает с заявленным размером страницы")
        for card in cards:
            anchor = card.select_one("a.event-inner[href]")
            url = urljoin(HOME, anchor["href"]) if anchor else ""
            parts = urlsplit(url)
            if (parts.scheme != "https" or not re.fullmatch(r"[a-z0-9-]+\.kassa24\.ru", parts.netloc)
                    or not re.fullmatch(r"/event/[a-z0-9-]+/?", parts.path)):
                raise ValueError("неверная ссылка на карточку концертного каталога")
            url = parts._replace(path=parts.path.rstrip("/"), query="", fragment="").geturl()
            if url in seen:
                raise ValueError("концертный каталог повторяет карточки при переходе страницы")
            seen.add(url)
            host = parts.netloc.split(".")[0]
            if host in HOST_CITIES:
                regional.append(dict(url=url, city=HOST_CITIES[host], title=_text(card.select_one("h3")),
                                     dates=_text(card.select_one(".text--date")), price=_text(card.select_one(".text--price"))))
        if len(seen) == total:
            return regional
    raise ValueError("достигнут предел страниц концертного каталога")


def _stamp(value):
    if not isinstance(value, str) or not re.fullmatch(r"20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}(?::00)?\+03:00", value):
        raise ValueError("нет точной даты, года и московского времени")
    return datetime.fromisoformat(value).astimezone(MOSCOW)


def _detail_slots(soup, schema):
    first = _stamp(schema.get("startDate"))
    rows = soup.select(".event-dates")
    if not rows:
        if schema.get("endDate") and _stamp(schema["endDate"]).date() != first.date():
            raise ValueError("у многодневной карточки отсутствуют явные сеансы")
        return [first]
    last = _stamp(schema["endDate"]) if schema.get("endDate") else first
    if not timedelta(0) <= last - first <= timedelta(days=366):
        raise ValueError("противоречивый интервал расписания")
    slots = set()
    for row in rows:
        dates = _date_marks(_text(row.select_one("strong")))
        clock = re.fullmatch(r"([0-2]\d):([0-5]\d)", _text(row.select_one(".text--time")))
        if len(dates) != 1 or not clock:
            raise ValueError("не читается дата или время отдельного сеанса")
        day, month, year = dates[0]
        # Без года строка принимается, только если она однозначно попадает в
        # точные, датированные с годом границы этой же карточки.
        options = []
        for candidate_year in [year] if year else range(first.year, last.year + 1):
            try:
                when = datetime(candidate_year, month, day, int(clock[1]), int(clock[2]), tzinfo=MOSCOW)
            except ValueError:
                continue
            if first <= when <= last:
                options.append(when)
        if len(options) != 1:
            raise ValueError("год или время отдельного сеанса не подтверждаются расписанием")
        slots.add(options[0])
    if first not in slots or last not in slots:
        raise ValueError("видимое расписание расходится с датированными границами карточки")
    return sorted(slots)


def _physical_city(locality, address, venue, listing_city):
    if _norm(locality) != _norm(listing_city) or not address:
        raise Held("адрес не подтверждает город витрины")
    # Исключения подтверждены по физическим адресам площадок, а не только по
    # названию города на карточке. Не угадываем населённые пункты в других районах.
    if listing_city == "Симферополь" and "мрамор" in _norm(venue) and re.search(r"\b(?:село|с\.)\s+Мраморное\b", address, re.I):
        return "Мраморное"
    if listing_city == "Ялта" and "дом музей а с пушкина" == _norm(venue) and re.search(r"\bГурзуф\b", address, re.I):
        return "Гурзуф"
    if listing_city == "Ялта" and _norm(venue) == "ливадийский дворец" and re.search(r"\bЛивадия\b", address, re.I):
        return "Ялта"  # Ливадия — курируемый алиас витрины в cities.json.
    if (listing_city == "Ялта" and "palmira palace" in _norm(venue)
            and re.search(r"\bКурпаты\b", address, re.I) and re.search(r"\b12А\b", address, re.I)):
        return "Ялта"
    if RURAL.search(address) and not (listing_city == "Севастополь" and _norm(venue) == "скельская пещера"
                                     and "орлиновский" in _norm(address)):
        raise Held(f"требуется подтверждение физического населённого пункта ({address})")
    other = re.search(r"\b(?:г\.|город\s+)\s*([^,;]+)", address, re.I)
    if other and _norm(other[1]) != _norm(listing_city):
        raise Held(f"явный населённый пункт в адресе расходится с витриной ({address})")
    return listing_city


def _detail_events(html, card, now, latest):
    soup = BeautifulSoup(html, "html.parser")
    schemas = []
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            value = json.loads(tag.string or "")
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict) and value.get("@type") in ("Event", "MusicEvent"):
            schemas.append(value)
    if len(schemas) != 1:
        raise ValueError("нет однозначной JSON-LD карточки события")
    schema = schemas[0]
    url = card["url"]
    title = schema.get("name") or ""
    if (_operator_slug(url) != _operator_slug(schema.get("url")) or not isinstance(title, str)
            or not title.strip() or _norm(title) != _norm(_text(soup.select_one("main h1")))):
        raise ValueError("карточка и её JSON-LD не совпадают")
    if str(schema.get("eventStatus")).rsplit("/", 1)[-1] != "EventScheduled":
        raise Held("статус сеанса требует сверки")
    slots = _detail_slots(soup, schema)
    if not any(now < slot and slot.date() <= latest for slot in slots):
        return []
    location = schema.get("location") or {}
    if not isinstance(location, dict):
        raise ValueError("не читается площадка в JSON-LD")
    address = location.get("address") or {}
    if not isinstance(address, dict) or not isinstance(location.get("name"), str):
        raise ValueError("не читается площадка в JSON-LD")
    venue = location["name"].strip()
    street = address.get("streetAddress")
    locality = address.get("addressLocality")
    if not venue or not isinstance(street, str) or not isinstance(locality, str):
        raise Held("нет точного адреса площадки")
    city = _physical_city(locality, street, venue, card["city"])
    body = schema.get("description") or ""
    description = re.sub(r"\s+", " ", BeautifulSoup(body, "html.parser").get_text(" ")).strip() if isinstance(body, str) and body else ""
    aliases = {
        ("Севастополь", "ретрокинотеатр украина"): (r"\bЛенина,?\s*35\b", "Ретрокинотеатр"),
        ("Симферополь", "дкп"): (r"\bКиевская,?\s*115\b", "Дворец культуры профсоюзов"),
        ("Ялта", "palmira palace resort spa"): (r"\bКурпаты\b", "Отель Palmira Palace Resort & SPA"),
    }
    alias = aliases.get((city, _norm(venue)))
    if alias and re.search(alias[0], street, re.I):
        venue = alias[1]
    raw_price = re.sub(r"\s+", " ", card["price"]).strip()
    price = raw_price if len(slots) == 1 and re.fullmatch(r"(?:от\s+)?\d[\d ]*(?:\s*[-–]\s*\d[\d ]*)?\s*₽", raw_price) else None
    return [dict(source_url=url, ticket_url=url, source_channel=KEY, artist=title.strip(), venue=venue,
                 source_city=city, date=slot.date().isoformat(), time=slot.strftime("%H:%M"),
                 event_type="концерт", description=description, price=price)
            for slot in slots if now < slot and slot.date() <= latest]


def _links(event):
    return (event.get("source_url"), event.get("ticket_url"), *(event.get("additional_sources") or []))


def _match_session(candidate, peers, same_event, same_venue):
    slug = _operator_slug(candidate["source_url"])
    exact, semantic = [], []
    program = _norm(candidate["artist"])
    program_words = set(program.split())
    quotes = {_norm(value) for value in re.findall(r'[«"]([^»"]+)[»"]',
                                                  f"{candidate['artist']} {candidate['description']}")}
    quotes = {value for value in quotes if len(value) >= 12 and value not in _norm(candidate["venue"])}
    body = _norm(candidate["description"])
    for row in peers:
        if row.get("source_city") != candidate["source_city"] or not row.get("venue"):
            continue
        same_place = _norm(row["venue"]) == _norm(candidate["venue"]) or same_venue(candidate, row)
        if not same_place:
            continue
        names = _norm(row.get("artist")).split()
        full_name = re.fullmatch(r"[А-ЯЁ][а-яё]{3,}[ая] [А-ЯЁ][а-яё]{4,}", row.get("artist") or "")
        mentioned = full_name and re.search(r"\b" + re.escape(names[0][:-1]) + r"[а-я]{1,2} "
                                            + re.escape(names[1]) + r"\b", body)
        ensemble = len(names) >= 3 and (row.get("artist") or "").count(",") >= 2 and set(names) <= program_words
        if slug and any(_operator_slug(link) == slug for link in _links(row)):
            exact.append(row)
        elif same_event({**candidate, "venue": row["venue"]}, row):
            semantic.append(row)
        elif mentioned or ensemble or (len(program_words) >= 4 and program_words == set(names)):
            semantic.append(row)
        elif any(re.search(r"\b" + re.escape(value) + r"\b", _norm(row.get("description")))
                 for value in {program, *quotes} if len(value) >= 12):
            semantic.append(row)
    return exact or semantic


def process_kassa24(existing, all_events, source_stats, *, same_event, same_venue, now=None,
                    fetch_catalog=_get_catalog, fetch_detail=_get_detail):
    now = now or datetime.now(MOSCOW)
    now = now.astimezone(MOSCOW) if now.tzinfo else now.replace(tzinfo=MOSCOW)
    latest = now.date() + timedelta(days=90)
    print(f"Читаю {KEY} ({TITLE}, поиск кандидатов и билетных ссылок)...")
    stats = dict(title=TITLE, posts=0, extracted=0, urls=set())
    if source_stats is not None:
        source_stats[KEY] = stats
    try:
        cards = _catalog_rows(fetch_catalog)
    except (ValueError, httpx.HTTPError) as error:
        print(f"  Ошибка: {error}")
        return
    stats["posts"] = len(cards)
    days = [now.date() + timedelta(days=i) for i in range(91)]
    nearby = {(day.day, day.month) for day in days}
    peers = defaultdict(list)
    for row in [*existing, *all_events]:
        peers[row.get("date"), row.get("time")].append(row)
    checked = errors = matched = held = 0
    for card in cards:
        url = card["url"]
        marks = _date_marks(card["dates"])
        if not marks:
            held += 1
            print(f"  Отложено {KEY}: {url} — в каталоге нет даты сеанса")
            continue
        if len(marks) == 1 and marks[0][:2] not in nearby:
            continue
        if checked >= MAX_DETAILS:
            print(f"  Проверить источник {KEY}: достигнут лимит {MAX_DETAILS} подробных карточек")
            break
        checked += 1
        try:
            candidates = _detail_events(fetch_detail(url), card, now, latest)
        except Held as error:
            held += 1
            print(f"  Отложено {KEY}: {url} — {error}")
            continue
        except (ValueError, httpx.HTTPError) as error:
            errors += 1
            print(f"  Проверить источник {KEY}: {url} — {error}")
            continue
        for candidate in candidates:
            slot = candidate["date"], candidate["time"]
            matches = _match_session(candidate, peers[slot], same_event, same_venue)
            if len(matches) > 1:
                held += 1
                print(f"  Отложено {KEY}: {url} {slot[0]} {slot[1]} — несколько совпадений; нужна сверка")
                continue
            if matches:
                matched += 1
                old = matches[0]
                if old.get("cancelled") or old.get("moderation_status") == "rejected" or url in _links(old):
                    continue
                if not old.get("ticket_url"):
                    old["ticket_url"] = url
                else:
                    old["additional_sources"] = list(dict.fromkeys([*(old.get("additional_sources") or []), url]))
                continue
            if any(same_event(candidate, peer) for peer in peers[slot]):
                held += 1
                print(f"  Отложено {KEY}: {url} {slot[0]} {slot[1]} — возможное совпадение, адрес требует сверки")
                continue
            decision = classify_event(candidate)
            scenic = SCENIC.search(candidate["artist"]) or SCENIC.match(candidate["description"].lstrip('«" '))
            if scenic or decision.action != "publish" or decision.reason in {"concert_program", "concert_source"}:
                held += 1
                reason = "сценический или смешанный формат" if scenic else decision.reason
                print(f"  Отложено {KEY}: {url} {slot[0]} {slot[1]} — {reason}")
                continue
            candidate.update(needs_review=True, editorial_review="Касса24: подтвердить программу и сеанс по первоисточнику")
            all_events.append(candidate)
            peers[slot].append(candidate)
            stats["extracted"] += 1
            stats["urls"].add(url)
    if checked and checked == errors:
        print("  Ошибка: все запрошенные подробные карточки Кассы24 недоступны")
    print(f"  Касса24: подробных карточек {checked}, совпадений {matched}, кандидатов {stats['extracted']}, удержано {held}")
