"""Сборщик концертов с afishagoroda.ru для городов Крыма."""

import json
import re
from datetime import date, datetime, timedelta
from typing import Optional, Tuple
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

CITIES = (
    {"subdomain": "sim", "city": "Симферополь"},
    {"subdomain": "sev", "city": "Севастополь"},
    {"subdomain": "yalta", "city": "Ялта"},
    {"subdomain": "alushta", "city": "Алушта"},
    {"subdomain": "kokt", "city": "Коктебель"},
    {"subdomain": "sudak", "city": "Судак"},
    {"subdomain": "kerch", "city": "Керчь"},
    {"subdomain": "feo", "city": "Феодосия"},
    {"subdomain": "evp", "city": "Евпатория"},
)
MONTHS = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6, "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12}
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MestovNet/1.0)"}
NON_MUSIC_MARKERS = ("стендап", "stand up", "стэнд-ап")


def _parse_date_time(text: str, today: date) -> Tuple[Optional[str], Optional[str]]:
    match = re.search(r"(\d{1,2})\s+([а-яё]+).*?(\d{1,2}:\d{2})", text.lower())
    if not match or match.group(2) not in MONTHS:
        return None, None
    try:
        month, day = MONTHS[match.group(2)], int(match.group(1))
        year = today.year + int((month, day) < (today.month, today.day))
        return date(year, month, day).isoformat(), match.group(3)
    except ValueError:
        return None, None


def parse_listing(html: str, city: str, base_url: str, today: date) -> list[dict]:
    posts = []
    for card in BeautifulSoup(html, "html.parser").select(".events-elem"):
        content = card.select_one(".events-elem_content")
        title = content.select_one("a.title[href]") if content else None
        when = content.select_one(".date--date-start") if content else None
        place = content.select_one(".place") if content else None
        if not title or not when or not place:
            continue
        event_date, event_time = _parse_date_time(when.get_text(" ", strip=True), today)
        if not event_date:
            continue
        artist, venue = title.get_text(" ", strip=True), place.get_text(" ", strip=True)
        if any(marker in artist.lower() for marker in NON_MUSIC_MARKERS):
            continue
        url = title["href"] if title["href"].startswith("http") else base_url + title["href"]
        price = content.select_one(".price")
        image = card.select_one("img.img[src]")
        image_url = image["src"] if image else None
        if image_url and image_url.startswith("/"):
            image_url = base_url + image_url
        posts.append({"date": event_date, "image": image_url, "_city": city,
            "text": f"{artist} — концерт. {venue}, {city}. {event_date} {event_time}. Ссылка: {url}",
            "_prefilled": {"artist": artist, "venue": venue, "date": event_date, "time": event_time,
                "price": price.get_text(" ", strip=True) if price else None, "event_type": "концерт",
                "description": f"{artist} — концерт в {venue}, {city}.", "source_url": url}})
    return posts


MOSCOW = ZoneInfo("Europe/Moscow")
CONCERT_TYPES = {"Концерт", "MusicEvent"}


def _safe_url(raw, base_url, allowed_hosts):
    parts = urlsplit(urljoin(base_url, raw or ""))
    if parts.scheme != "https" or parts.netloc not in allowed_hosts:
        return None
    return parts._replace(query="", fragment="").geturl()


def _text(node):
    return node.get_text(" ", strip=True) if node else ""


def _clock(raw):
    # A bare date does not establish a midnight performance.
    if not isinstance(raw, str) or not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", raw):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.astimezone(MOSCOW) if dt.tzinfo else dt.replace(tzinfo=MOSCOW)
    except ValueError:
        return None


def _is_city(address, city):
    if not isinstance(address, dict):
        return False
    locality = address.get("addressLocality")
    normalize = lambda value: str(value or "").casefold().replace("ё", "е")
    if locality:
        return normalize(locality) == normalize(city)
    return bool(re.match(r"^(?:(?:г\.|город)\s*)?" + re.escape(normalize(city)) + r"(?=[,\s]|$)",
                         normalize(address.get("streetAddress")).strip()))


def _event_city(address, listing_city):
    if _is_city(address, listing_city):
        return listing_city
    # В витрине Симферополя есть отдельные концерты в обсерватории.
    if listing_city == "Симферополь" and isinstance(address, dict):
        street = str(address.get("streetAddress") or "")
        if address.get("addressLocality") == "Научный" and re.search(r"\bНаучный\b", street, re.I):
            return "Научный"
    return None


def _first_event_schema(soup):
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            schema = json.loads(tag.string or "")
        except (ValueError, TypeError):
            continue
        if isinstance(schema, dict) and schema.get("@type") in {"Event", "MusicEvent"}:
            return schema
    return {}


def _post(artist, venue, when, price, description, url, image, city):
    event_date = when.date().isoformat()
    event_time = when.strftime("%H:%M")
    return {"date": event_date, "image": image, "_city": city,
            "text": f"{artist} — концерт, {venue}, {city}, {event_date} {event_time}.",
            "_prefilled": {"artist": artist, "venue": venue, "date": event_date, "time": event_time,
                           "price": price, "event_type": "концерт", "description": description, "source_url": url}}


def parse_detail(html, url, city, listing_price=None, *, warn=print):
    soup = BeautifulSoup(html, "html.parser")
    schema = _first_event_schema(soup)
    if not schema:
        warn(f"{url} — нет разметки события на странице")
        return []
    kinds = {_text(node) for node in soup.select(".hero__kind span")}
    if not CONCERT_TYPES.intersection(kinds | {schema.get("@type")}):
        return []
    status = schema.get("eventStatus")
    if not isinstance(status, str) or status.rsplit("/", 1)[-1] != "EventScheduled":
        warn(f"{url} — статус события изменился, проверьте вручную")
        return []
    host = urlsplit(url).netloc
    canonical = _safe_url(schema.get("url"), url, {host})
    venue = schema.get("location") or {}
    actual_city = _event_city(venue.get("address"), city) if isinstance(venue, dict) else None
    if not actual_city or canonical != url:
        warn(f"{url} — город или ссылка не совпадает с карточкой")
        return []
    artist, venue_name = schema.get("name"), venue.get("name")
    about = soup.select_one("#h-about")
    content = about.find_next_sibling() if about else None
    programme = _text(content)
    if actual_city == "Севастополь" and venue_name and venue_name.casefold() == "центр культуры и искусства":
        address = venue["address"].get("streetAddress") or ""
        if re.search(r"\bЛенина\s*[,]?\s*(?:д\.\s*)?25\b", address, re.I):
            venue_name = "Севастопольский ЦКиИ"
    if "В гостях у Айвазовского" in (artist or "") and "Новая гармония" in programme:
        artist = "Крымский камерный оркестр «Новая гармония»"

    if not artist or not venue_name or any(marker in artist.lower() for marker in NON_MUSIC_MARKERS):
        return []
    photos = schema.get("image") or []
    photos = [photos] if isinstance(photos, str) else photos
    image_hosts = {"afishagoroda.ru", "www.afishagoroda.ru", host}
    image = next((value for item in photos if isinstance(item, str)
                  and (value := _safe_url(item, url, image_hosts))), None)
    if not image:
        poster = soup.select_one(".hero__poster img[src]")
        image = _safe_url(poster["src"], url, image_hosts) if poster else None
    # Prefer the visible programme to the SEO description, which often opens with ticket copy.
    description = programme or schema.get("description") or f"{artist} — концерт в {venue_name}, {actual_city}."
    price = listing_price
    if not price:
        offer = schema.get("offers") or {}
        if isinstance(offer, dict) and offer.get("priceCurrency") == "RUB" and offer.get("price") is not None:
            price = f'{offer["price"]} ₽'
    sessions = []
    for row in soup.select(".k-co"):
        stamp = row.select_one("time[datetime]")
        when = _clock(stamp["datetime"]) if stamp else None
        if when:
            sessions.append((when, _text(row.select_one(".k-co__p")) or price))
    if not sessions and (when := _clock(schema.get("startDate"))):
        detail_price = _text(soup.select_one(".k-co .k-co__p"))
        sessions.append((when, detail_price or price))
    if not sessions:
        warn(f"{url} — нет точного расписания")
    return [_post(artist, venue_name, day, cost, description, url, image, actual_city) for day, cost in sessions]


def parse_card_links(html, base_url, *, warn=print):
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("li[data-event-card], .events-elem")
    if not cards:
        # The site explicitly marks a legitimate empty search.
        if not soup.select_one("#h-list") or not soup.select_one(".k-empty"):
            warn(f"{base_url} — отсутствуют карточки и подтверждение пустой выдачи")
        return []
    result = {}
    for card in cards:
        link = card.select_one(".k-rich__t a[href], a.k-card__t[href], a.title[href]")
        if not link:
            continue
        name = _text(link).lower()
        if any(marker in name for marker in NON_MUSIC_MARKERS):
            continue
        # The concert listing also contains cross-category events. Confirm each card on detail.
        url = _safe_url(link["href"], base_url, {urlsplit(base_url).netloc})
        if url and urlsplit(url).path.startswith("/events/"):
            result[url] = _text(card.select_one(".k-rich__buy .tnum, .k-card__p, .price")) or None
    if not result and not all(any(marker in _text(card).lower() for marker in NON_MUSIC_MARKERS) for card in cards):
        warn(f"{base_url} — карточки найдены, ссылки на события не прочитаны")
    return list(result.items())


def _fetch_html(url):
    response = httpx.get(url, headers=HEADERS, follow_redirects=True, timeout=15)
    response.raise_for_status()
    # Do not silently use the landing page of a different city.
    expected, actual = urlsplit(url), urlsplit(str(response.url))
    if (expected.netloc, expected.path.rstrip("/")) != (actual.netloc, actual.path.rstrip("/")):
        raise ValueError(f"неожиданное перенаправление на {actual.geturl()}")
    return response.text


def fetch_all_crimea(days_back: int = 90, *, today=None, fetch_html=_fetch_html, warn=print) -> list[dict]:
    today = today or datetime.now(MOSCOW).date()
    latest = today + timedelta(days=max(days_back, 0))
    posts, seen = [], set()

    def alert(message):
        warn(f"  Проверить источник afisha_goroda: {message}")

    for city in CITIES:
        base_url = f"https://{city['subdomain']}.afishagoroda.ru"
        try:
            listing = fetch_html(base_url + "/events/koncert")
        except (ValueError, httpx.HTTPError) as error:
            alert(f"{city['city']} — {error}")
            continue
        for url, price in parse_card_links(listing, base_url, warn=alert):
            try:
                detailed = parse_detail(fetch_html(url), url, city["city"], price, warn=alert)
            except (ValueError, httpx.HTTPError) as error:
                alert(f"{url} — {error}")
                continue
            for post in detailed:
                event = post["_prefilled"]
                key = (url, event["date"], event["time"])
                if today.isoformat() <= event["date"] <= latest.isoformat() and key not in seen:
                    seen.add(key)
                    posts.append(post)
    return posts
