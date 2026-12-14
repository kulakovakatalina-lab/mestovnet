"""Public listings of the Kazachya Bay centre and Palace of Culture of Fishermen."""
from datetime import date, datetime, timedelta
import re
from urllib.parse import unquote, urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import httpx

MKC = "https://mkcsev.ru/events/"
DKR = "https://xn--b1aebw4ab.xn--p1ai/afishakicsevastopol/"
CONFIG = {
    "mkc_sev": ("Бухта Казачья", MKC),
    "sev_dkr": ("Дворец культуры рыбаков", DKR),
}
MONTH = dict(zip("января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split(), range(1, 13)))
STAMP = re.compile(
    r"(?<![\d–—-])(?P<day>[0-3]?\d)\s+(?P<month>" + "|".join(MONTH)
    + r")\s*(?:(?P<year>20\d{2})\s*(?:г\.?)?\s*)?(?:[,.]\s*)?(?:в\s+)?(?P<hour>[0-2]?\d)[:.](?P<minute>[0-5]\d)\b",
    re.I,
)
MUSIC = re.compile(r"\b(?:концерт(?!н\w*\s+зал)\w*|жив\w*\s+(?:музык\w*|звук\w*)|вокальн\w*\s+программ\w*)\b", re.I)
OTHER = re.compile(r"\b(?:танцевальн\w*\s+сказк\w*|балет\w*|драма|стендап|спектакл\w*|интерактивн\w*\s+представлен\w*)\b", re.I)
PRICE = re.compile(r"(?:стоимость\s+(?:входа|билет\w*)\s*[:—–-]?\s*)?\b(?P<price>(?:от\s+)?\d[\d \u00a0]*(?:[–—-]\s*\d[\d \u00a0]*)?\s*(?:₽|рубл\w*|руб\.?))", re.I)
CANCELLED = re.compile(r"\b(?:отмен[её]н[аоы]?|отмена|перен[её]с[её]н[аоы]?|перенос)\b", re.I)


def _same_origin(raw, url):
    target = urljoin(url, raw)
    parsed = urlsplit(target)
    if parsed.scheme != "https" or parsed.netloc != urlsplit(url).netloc:
        return None
    return parsed._replace(fragment="").geturl()


def _text(node, sep=" "):
    return node.get_text(sep, strip=True) if node else ""


def _get(url):
    response = httpx.get(url, timeout=15, headers={"User-Agent": "MestovNet/1.0"})
    response.raise_for_status()
    return response.text


def _session(day, month, year, hour, minute, today):
    try:
        # Undated winter programmes should cross New Year. Recent expired shows stay expired.
        days = [date(value, month, day) for value in (year or today.year,)]
        if not year:
            for other in (today.year - 1, today.year + 1):
                try:
                    days.append(date(other, month, day))
                except ValueError:
                    pass
        when = min(days, key=lambda value: abs((value - today).days))
        if not 0 <= hour <= 23:
            return None
        return when.isoformat(), f"{hour:02}:{minute:02}"
    except ValueError:
        return None


def _text_sessions(text, today):
    sessions = set()
    for m in STAMP.finditer(text):
        # «19—31 декабря» is a run range and does not specify which days have sessions.
        if re.search(r"\d\s*[-–—]\s*$", text[:m.start()]):
            continue
        slot = _session(int(m["day"]), MONTH[m["month"].lower()], int(m["year"]) if m["year"] else None,
                        int(m["hour"]), int(m["minute"]), today)
        if slot:
            sessions.add(slot)
    return sessions


def _ticket_slots(section):
    result = {}
    for link in section.select("a[href]"):
        target = link["href"]
        parsed = urlsplit(target)
        match = re.fullmatch(r"/scheme/[A-Fa-f0-9]+/(20\d\d-\d\d-\d\d)/(\d\d:\d\d)/?", unquote(parsed.path))
        if parsed.scheme != "https" or parsed.netloc != "mkcsev.tn-cloud.ru" or not match:
            continue
        try:
            date.fromisoformat(match[1])
            datetime.strptime(match[2], "%H:%M")
        except ValueError:
            continue
        result[match.groups()] = target
    return result


def _price(text):
    if re.search(r"\b(?:вход\s+свободный|бесплатный\s+вход)\b", text, re.I):
        return "Бесплатно"
    match = PRICE.search(text)
    return match["price"].strip() if match else None


def _event(title, body, venue, url, slot, image=None, ticket_url=None):
    artist = title
    if "Ольга Панкратова" in body and re.search(r"оркестр.*Валентина Таева", body, re.I):
        artist = "Ольга Панкратова, Севастопольский эстрадный оркестр Валентина Таева"
    event = {"date": slot[0], "time": slot[1], "artist": artist, "venue": venue,
             "event_type": "концерт", "description": body, "price": _price(body),
             "source_url": url, "source_city": "Севастополь"}
    if title != artist:
        event["description"] = f"{title}. {body}"
    if ticket_url:
        event["ticket_url"] = ticket_url
    return event, image


def _mkc_published(info):
    stamp = _text(info.select_one(".post-date")) if info else ""
    try:
        day, month, year = stamp.casefold().split()
        return date(int(year), MONTH[month], int(day))
    except (ValueError, KeyError):
        return None


def parse_mkc_listing(html, url, *, published_since=None):
    soup = BeautifulSoup(html, "html.parser")
    anchors = soup.select(".wt-post-title a[href]")
    links = {_same_origin(a["href"], url) for a in anchors}
    links = sorted(link for link in links if link and urlsplit(link).path.count("/") >= 4
                   and urlsplit(link).path.startswith("/events/"))
    next_link = next((_same_origin(a["href"], url) for a in soup.select('a[href*="PAGEN_1="]')
                      if _text(a).lower() in {"вперед", "вперёд"}), None)
    if not links:
        raise ValueError("список МКЦ не содержит карточек")
    # Архив идёт от новых публикаций к старым. Смешанную страницу
    # читаем целиком. Неизвестная дата не доказывает конец окна.
    if published_since is not None and all(
        (published := _mkc_published(a.find_parent(class_="wt-post-info"))) is not None and published < published_since
        for a in anchors
    ):
        print(f"  МКЦ: окно публикаций с {published_since}, более ранние анонсы не проверялись")
        return [], None
    return links, next_link


def parse_mkc_detail(html, url, today, warn=print):
    soup = BeautifulSoup(html, "html.parser")
    section = soup.select_one(".blog-detail")
    if section is None:
        warn(f"{url} — не удалось прочитать карточку МКЦ")
        return []
    title = _text(section.select_one(".wt-post-title"))
    body = _text(section.select_one(".wt-post-text"))
    if not title or not body:
        warn(f"{url} — карточка МКЦ без названия или программы")
        return []
    if CANCELLED.search(f"{title} {body}"):
        warn(f"{url} — возможный перенос или отмена, проверьте вручную")
        return []
    if OTHER.search(title) or not MUSIC.search(f"{title} {body}"):
        return []
    tickets = _ticket_slots(section)
    # За точку отсчёта для дат без года берём публикацию самой карточки.
    published = _mkc_published(section)
    if published is None and not tickets and any(not m["year"] for m in STAMP.finditer(body)):
        warn(f"{url} — нет года концерта и даты публикации для его определения")
        return []
    slots = _text_sessions(body, published or today)
    if tickets:
        if slots and not slots <= tickets.keys():
            warn(f"{url} — даты или время в описании и билетах различаются")
            return []
        slots = tickets.keys()
    if not slots:
        warn(f"{url} — концерт без точного расписания")
        return []
    media = section.select_one(".wt-post-media")
    image_link = media.select_one('a[href*="/upload/"]') if media else None
    image_node = media.select_one("img[src]") if media else None
    image = _same_origin(image_link["href"], url) if image_link else _same_origin(image_node["src"], url) if image_node else None
    return [_event(title, body, CONFIG["mkc_sev"][0], url, slot, image, tickets.get(slot)) for slot in sorted(slots)]


def parse_dkr(html, url, today, warn=print):
    soup = BeautifulSoup(html, "html.parser")
    seen_rows, found = 0, []
    for section in soup.select("section.elementor-top-section"):
        widgets = section.select(".elementor-widget-text-editor .elementor-widget-container")
        if len(widgets) < 2:
            continue
        body = _text(widgets[0])
        schedule = " ".join(_text(w) for w in widgets[1:])
        if not any(month in schedule.lower() for month in MONTH):
            continue
        seen_rows += 1
        lines = list(widgets[0].stripped_strings)
        if not lines:
            continue
        title = lines[0]
        if OTHER.search(title) or not MUSIC.search(body):
            continue
        slots = _text_sessions(schedule, today)
        if CANCELLED.search(body) or not slots:
            warn(f"{url} — «{title}»: отмена или неоднозначное расписание")
            continue
        image_node = section.select_one("img[src]")
        # The WordPress site uses both equivalent representations of its own domain.
        image = urljoin(url, image_node["src"]) if image_node else None
        if image and (urlsplit(image).scheme != "https" or urlsplit(image).hostname not in {urlsplit(DKR).hostname, "севдкр.рф"}):
            image = None
        ticket = next((a["href"] for a in section.select("a[href]")
                       if a["href"].startswith("https://sevastopol.kassa24.ru/event/")), None)
        found.extend(_event(title, body, CONFIG["sev_dkr"][0], url, slot, image, ticket) for slot in sorted(slots))
    if not seen_rows:
        raise ValueError("афиша ДКР не содержит распознаваемых блоков расписания")
    return found


def _fetch_mkc(fetch_html, today, warn, max_pages):
    page, seen_pages, seen_cards, found = MKC, set(), set(), []
    published_since = today - timedelta(days=45)
    while page and len(seen_pages) < max_pages:
        if page in seen_pages:
            raise ValueError("повтор страницы списка МКЦ")
        seen_pages.add(page)
        links, page = parse_mkc_listing(fetch_html(page), page, published_since=published_since)
        for link in links:
            if link in seen_cards:
                continue
            seen_cards.add(link)
            try:
                found.extend(parse_mkc_detail(fetch_html(link), link, today, warn))
            except (ValueError, httpx.HTTPError) as error:
                warn(f"{link} — {error}")
    if page:
        warn(f"просмотрены первые {max_pages} страниц МКЦ, у списка есть продолжение")
    return found


def fetch_venue_events(source, *, today=None, days=90, fetch_html=_get, warn=print, max_pages=20):
    today = today or datetime.now(ZoneInfo("Europe/Moscow")).date()
    latest = today + timedelta(days=days)
    if source == "mkc_sev":
        rows = _fetch_mkc(fetch_html, today, warn, max_pages)
    elif source == "sev_dkr":
        rows = parse_dkr(fetch_html(DKR), DKR, today, warn)
    else:
        raise ValueError(f"неизвестный источник {source}")
    unique = {}
    for event, image in rows:
        day = date.fromisoformat(event["date"])
        if not today <= day <= latest:
            continue
        key = (event.get("ticket_url") or event["artist"].casefold(), event["date"], event["time"])
        if key in unique:
            current, _ = unique[key]
            if event["source_url"] != current["source_url"]:
                current.setdefault("additional_sources", []).append(event["source_url"])
            continue
        unique[key] = (event, image)
    return list(unique.values())


def process_sevastopol_venues(existing, all_events, source_stats, download_image,
                              *, fetch_html=_get, today=None, same_event=None):
    for source, (title, _) in CONFIG.items():
        print(f"Читаю {source} ({title})...")
        try:
            rows = fetch_venue_events(
                source, fetch_html=fetch_html, today=today,
                warn=lambda warning: print(f"  Проверить источник {source}: {warning}"),
            )
        except (ValueError, httpx.HTTPError) as error:
            print(f"  Ошибка: {error}")
            continue
        sent = []
        for event, image in rows:
            # One listing can contain several events. Compare its session, never its URL alone.
            old = next((row for row in existing if row.get("date") == event["date"]
                        and row.get("time") == event["time"] and (
                            row.get("ticket_url") and row["ticket_url"] == event.get("ticket_url")
                            or row.get("source_url") == event["source_url"] and row.get("artist") == event["artist"]
                            or same_event is not None and same_event(row, event))), None)
            if old:
                new_urls = [link for link in [event["source_url"], *event.get("additional_sources", [])]
                            if link != old.get("source_url")]
                if new_urls:
                    old["additional_sources"] = list(dict.fromkeys([*(old.get("additional_sources") or []), *new_urls]))
                continue
            event.update(source_channel=source, image=download_image(image) if image else None)
            all_events.append(event)
            sent.append(event)
        print(f"  Найдено событий: {len(rows)}")
        if source_stats is not None:
            source_stats[source] = dict(title=title, posts=len(rows), extracted=len(sent),
                                        urls={event["source_url"] for event in sent})
