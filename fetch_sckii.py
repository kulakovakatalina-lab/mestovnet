"""Официальная концертная афиша СЦКиИ. Структурированный разбор без LLM."""
from datetime import date, datetime, timedelta
import re
from urllib.parse import parse_qs, urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import httpx

ORIGIN = "https://xn--h1aduu.xn--p1ai"
LISTING = ORIGIN + "/afishes_cat/koncerty/"
VENUE = "Севастопольский ЦКиИ"
CITY = "Севастополь"
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
DAY = re.compile(r"\b(\d{1,2})\s+(" + "|".join(MONTHS) + r")\b(?:\s+(20\d\d|\d\d)\b(?![.:]))?", re.I)
CLOCK = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b")
PRICE = re.compile(r"стоимость билет(?:а|ов)\s*[:—–-]?\s*(\d[\d ]*)(?:[-–—]\s*(\d[\d ]*))?\s*(?:руб|₽)", re.I)


def _text(node):
    return " ".join(node.stripped_strings).replace("\xa0", " ").strip()


def _local_url(raw, base):
    url = urlsplit(urljoin(base, raw))
    if url.netloc not in (urlsplit(ORIGIN).netloc, "сцки.рф") or url.scheme not in ("https", "http"):
        raise ValueError("посторонний домен")
    return ORIGIN + url.path + (("?" + url.query) if url.query else "")


def _date(match, year=None):
    if not match or not (year or match[3]):
        raise ValueError("нет даты с годом")
    y = int(match[3] or year)
    return date(y + 2000 if y < 100 else y, MONTHS.index(match[2].lower()) + 1, int(match[1]))


def parse_listing(html, url=LISTING):
    soup = BeautifulSoup(html, "html.parser")
    cards = []
    for node in soup.select(".item.afisha"):
        link = node.select_one(".post-title a[href]")
        when = node.select_one(".post-date")
        if not link or not when:
            raise ValueError("изменилась разметка списка")
        detail = _local_url(link["href"], url)
        query = parse_qs(urlsplit(detail).query)
        if query.get("post_type") == ["afisha"] and query.get("p", [""])[0].isdigit():
            detail = ORIGIN + "/?post_type=afisha&p=" + query["p"][0]
        cards.append((detail, _date(DAY.search(_text(when))), _text(link)))
    if not cards:
        raise ValueError("пустая выдача СЦКиИ, проверьте разметку и доступность")
    nxt = soup.select_one('a[rel~="next"][href], a.next.page-numbers[href], .nav-previous a[href], a.nextpostslink[href]')
    return cards, _local_url(nxt["href"], url) if nxt else None


def _price(text):
    if re.search(r"по пригласительным.{0,60}бесплатно", text, re.I):
        return "Бесплатно по пригласительным"
    match = PRICE.search(text)
    if not match:
        return None
    return "–".join(f"{int(p.replace(' ', '')):,}".replace(",", " ") for p in match.groups() if p) + " ₽"


def _key(title):
    return re.sub(r"[^а-яa-z0-9]", "", title.lower().replace("ё", "е"))


def parse_detail(html, card):
    url, listed, title = card
    soup = BeautifulSoup(html, "html.parser")
    content = soup.select_one(".post-content")
    head = soup.select_one(".title h1")
    if not head or not content or _key(_text(head)) != _key(title):
        raise ValueError("заголовок не совпадает с карточкой")
    text = _text(content)
    if re.search(r"\b(?:отмен[аеё]|перен[её]с|перенос)", text, re.I):
        raise ValueError("возможная отмена или перенос, проверьте вручную")
    lead = content.find(["h1", "p"])
    if not lead:
        raise ValueError("нет описания")
    intro = _text(lead)
    if not re.search(r"Севастопольск\w+ центр\w* культуры и искусств|СЦКиИ", intro, re.I):
        raise ValueError("проверьте площадку")
    days = list(DAY.finditer(intro))
    times = set(CLOCK.findall(intro))
    if len(days) != 1 or len(times) != 1:
        raise ValueError("нет однозначной даты и времени")
    actual = _date(days[0], listed.year)
    if actual != listed:
        raise ValueError(f"в списке {listed}, в описании {actual}")
    hour, minute = times.pop()
    clock = f"{int(hour):02}:{minute}"
    meta = soup.select_one('meta[property="og:image"][content]')
    image = _local_url(meta["content"], url) if meta else None
    if image and not urlsplit(image).path.startswith("/wp-content/uploads/"):
        image = None
    name = re.sub(r"^Концерт\s+", "", title, flags=re.I)
    pre = dict(date=actual.isoformat(), time=clock, artist=name, venue=VENUE,
               event_type="концерт", price=_price(text), description=intro, source_url=url)
    return {"date": pre["date"], "image": image, "_city": CITY, "text": intro, "_prefilled": pre}


def _get(url):
    response = httpx.get(url, timeout=18, headers={"User-Agent": "MestovNet/1.0"})
    response.raise_for_status()
    return response.text


def fetch_all_crimea(days_back=90, *, today=None, fetch_html=_get, warn=print):
    """Каждая ссылка должна однозначно задавать программу и сеанс."""
    today = today or datetime.now(ZoneInfo("Europe/Moscow")).date()
    latest = today + timedelta(days=max(days_back, 0))
    url, visited, cards = LISTING, set(), {}
    while url:
        if url in visited or len(visited) >= 20:
            raise ValueError("зацикливание или слишком много страниц СЦКиИ")
        visited.add(url)
        page, url = parse_listing(fetch_html(url), url)
        for card in page:
            key = card[0]
            if key in cards and cards[key] != card:
                warn(f"{key} — несколько сеансов, проверьте вручную")
                cards[key] = None
            else:
                cards[key] = card
    posts = []
    for card in cards.values():
        if not card or not today <= card[1] <= latest:
            continue
        try:
            post = parse_detail(fetch_html(card[0]), card)
        except (ValueError, httpx.HTTPError) as error:
            warn(f"{card[0]} — {error}")
            continue
        if not post["image"]:
            warn(f"{card[0]} — нет оригинальной афиши")
        posts.append(post)
    return posts


def process_sckii(existing, all_events, source_stats, source_updates, download_image,
                  *, today=None, fetch_html=_get):
    """Вызвать после загрузки existing, до фильтрации и дедупликации."""
    warnings = []
    print(f"Читаю sckii ({VENUE})...")
    try:
        posts = fetch_all_crimea(today=today, fetch_html=fetch_html, warn=warnings.append)
    except (ValueError, httpx.HTTPError) as error:
        print(f"  Ошибка: {error}")
        return [str(error)]
    print(f"  Найдено событий: {len(posts)}")
    for post in posts:
        pre = post["_prefilled"]
        url = pre["source_url"]
        old = [e for e in existing if e.get("source_url") == url]
        if old:
            row = old[0]
            # В WordPress старый URL может быть переиспользован в новом сезоне.
            title = _key(pre["artist"])
            if (len(old) != 1 or row.get("date") != pre["date"]
                    or row.get("venue") != VENUE or row.get("source_status") == "cancelled"
                    or not title or not any(title in _key(row.get(field) or "") for field in ("artist", "description"))):
                warnings.append(f"{url} — программа, статус или дата изменились, проверьте вручную")
                continue
            event = dict(row)
            for field in ("time", "price"):
                if pre[field]:
                    event[field] = pre[field]
            if event == row:
                # Общий merge обнуляет поля, которых нет в его списке (ticket_url).
                continue
        else:
            event = dict(pre, source_channel="sckii", source_city=CITY,
                         image=download_image(post["image"]) if post["image"] else None)
        all_events.append(event)
        if source_updates is not None:
            source_updates[url] = {"cancelled": False}
    for warning in warnings:
        print(f"  Проверить источник sckii: {warning}")
    if source_stats is not None:
        urls = {e["source_url"] for e in all_events if e.get("source_channel") == "sckii"}
        source_stats["sckii"] = dict(title=VENUE, posts=len(posts), extracted=len(urls), urls=urls)
    return warnings
