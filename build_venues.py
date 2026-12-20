#!/usr/bin/env python3
"""Черновая сборка реестра заведений (venues.json) из events.json.

Что делает:
  1. Из строки venue отделяет «хвост-адрес» (в скобках, после запятой с улицей,
     либо дублирующий город) → база названия + кандидат в адрес.
  2. Нормализует базу названия (регистр, кавычки, ё) → ключ группировки.
  3. Группирует события по ключу, выбирает каноническое имя и город.
  4. Адрес: сначала из строки venue, иначе из description (редко), иначе пусто.
  5. Генерирует латинский slug транслитом.
  6. Пишет venues.json (черновик) + печатает отчёт и подозрения на дубли.

Это ЧЕРНОВИК для ручной проверки, не финальные данные.
"""

import json
import re
import difflib
from collections import defaultdict, Counter
from pathlib import Path

BASE_DIR = Path(__file__).parent
EVENTS_FILE = BASE_DIR / "events.json"
OUT_FILE = BASE_DIR / "venues.json"

KNOWN_CITIES = {
    "Мраморное",
    "Симферополь", "Ялта", "Севастополь", "Бахчисарай", "Судак", "Евпатория",
    "Керчь", "Коктебель", "Феодосия", "Алушта", "Саки", "Крым", "Симеиз",
    "Научный (Бахчисарайский р-н)", "Бахчисарайский район",
    "Бахчисарайский район, с. Путиловка",
}

# слова-маркеры того, что дальше идёт адрес
STREET_RE = re.compile(
    r"(ул\.|улиц|пр-т|проспект|пр\.|пл\.|площад|наб\.|набережн|шоссе|"
    r"переулок|бульвар|проезд|аллея|д\.\s?\d|\bдом\s?\d)",
    re.I,
)
# «что-то Число» в скобках или после запятой — тоже адрес
ADDR_NUM_RE = re.compile(r"[А-ЯЁа-яёA-Za-z].*\d")

# ── Курируемые слияния ────────────────────────────────────────────────────
# Группы норм-ключей, которые = одно физическое заведение.
# (canon_id, каноническое имя, город, [норм-ключи вариантов])
MERGE_GROUPS = [
    ("dzhaz-klub-irey-simferopol", "Джаз-клуб «Ирей»", "Симферополь", [
        "джаз-клуб ирей", "симферополь, джаз-клуб ирей",
    ]),
    # Сначала узнаём полное имя: отделение адреса иначе превращает
    # «Симферополь, ул. Горького, 10, Дом дворянского собрания» в город.
    ("dom-dvoryanskogo-sobraniya", "Дом дворянского собрания", "Симферополь", [
        "дом дворянского собрания",
        "симферополь, ул. горького, 10, дом дворянского собрания",
    ]),
    ("chistye-prudy", "Чистые пруды", "Симферополь", ["чистые пруды", "ресторан чистые пруды"]),
    ("kamelot", "Камелот", "Керчь", ["камелот", "клуб камелот"]),
    ("krao-hall", "Концертный зал КРаО (Научный)", "Научный", ["концертный зал крао", "концертный зал крао (научный)"]),
    ("sevtyuz-main", "СевТЮЗ (Основная сцена)", "Севастополь", ["севтюз (основная сцена)", "севастопольский театр юного зрителя, основная сцена"]),
    ("boombox", "Boombox", "Севастополь", ["boombox", "бар бумбокс", "бумбокс"]),
    ("ribiza", "Ribiza", "Симферополь", ["ribiza", "бар ribiza"]),
    # Один официальный канал, адрес и площадка; варианты подтверждены
    # недельными афишами artcafesnezhinka/1991 и /2041.
    ("art-kafe-snezhinka", "Арт-кафе «Снежинка»", "Севастополь", [
        "арт-кафе снежинка", "снежинка", "арт-кафе снежинка, большая морская, 19",
    ]),
    ("smu-tchaikovsky", "Музыкальное училище им. П.И. Чайковского", "Симферополь", [
        "музыкальное училище им. п.и. чайковского", "музыкальное училище им. п. и. чайковского",
        "музыкальное училище им. чайковского", "музыкальное училище имени п. и. чайковского",
    ]),
    ("teatr-chehova-yalta", "Театр им. А.П. Чехова", "Ялта", [
        "театр им. а. п. чехова", "театр им. а.п. чехова",
        "театр имени а.п. чехова", "ялтинский театр им. чехова",
        "колонный зал театра им. а.п. чехова",
    ]),
    ("dom-muzey-chehova", "Дом-музей А.П. Чехова (Белая дача)", "Ялта", [
        "дом-музей а.п. чехова (белая дача)", "дом-музей им. а.п. чехова",
    ]),
    # ДК «Корабел» в Керчи: название с городом и без, «дом культуры»,
    # малый и театральный залы — одна площадка на ул. Орджоникидзе, 88.
    ("kdk-korabel-kerch", "ДК «Корабел»", "Керчь", [
        "корабел", "кдк корабел", "дк корабел", "дом культуры корабел",
        "керчь, дк корабел", "малый зал дк корабел",
        "дк корабел, малый зал", "дк корабел, театральный зал",
    ]),
    ("restoran-u-chernogo-morya", "Ресторан «У Чёрного моря»", "Севастополь", [
        "ресторан у черного моря", "ресто-бар у черного моря",
    ]),
    ("krongs", "Krongs", "Севастополь", ["krongs", "кронгс", "кронгс паб"]),
    ("santa-barbara", "Санта Барбара", "Симферополь", [
        "santa barbara", "санта барбара",
    ]),
    ("krymskiy-muz-teatr", "Крымский музыкальный театр", "Симферополь", [
        "музыкальный театр", "крымский музыкальный театр",
    ]),
    ("art-kovcheg", "Арт-Ковчег", "Бахчисарайский район, с. Путиловка", [
        "арт-ковчег", "арт-ковчег, с. путиловка",
    ]),
    ("yalta-inturist", "Отель «Ялта-Интурист»", "Ялта", [
        "отель ялта-интурист", "прогулочная аллея отеля ялта-интурист",
        "пляж изумрудный, отель ялта-интурист",
    ]),
    ("akvamarin", "Отель «Аквамарин»", "Севастополь", [
        "отель аквамарин", "отель аквамарин, летняя сцена",
        "курортный комплекс аквамарин, летняя сцена",
    ]),
    ("palmira-palace", "Palmira Palace", "Ялта", [
        "palmira palace", "palmira palace resort & spa", "отель пальмира палас",
    ]),
    ("yubileyny", "Концертный зал «Юбилейный»", "Ялта", [
        "юбилейный", "концертный зал юбилейный",
        "малый зал концертного зала юбилейный",
    ]),
    ("dof", "Дом офицеров флота", "Севастополь", ["дом офицеров флота", "доф"]),
    ("dk-profsoyuzov", "Дворец культуры профсоюзов", "Симферополь", [
        "дк профсоюзов", "дворец культуры профсоюзов",
    ]),
    ("mriya", "Мрия", "Ялта", ["мрия", "мрия, бальный зал"]),
    ("mramornaya-peschera", "Мраморная пещера", "Мраморное", [
        "мраморная пещера", "пещера мраморная", "пещера мраморная (мраморное)",
    ]),
    ("naberezhnaya-yalta", "Набережная Ялты", "Ялта", [
        "набережная", "набережная ялты",
    ]),
    ("ali-bair", "Эко-пространство «Али-Баир»", "Севастополь", [
        "али-баир", "эко-пространство али баир", "эко-пространство али-баир",
        "эко-пространство али-баир, байдарская долина (с. широкое)",
        "байдарская долина, alibair",
    ]),
    ("paniya-park", "Пания Парк", "Бахчисарайский район", [
        "пания парк, деревня мастеров, с. соколиное",
        "таверна дирижабль, пания парк, деревня мастеров",
    ]),
    ("rodnoe-gnezdo", "Усадьба «Родное гнездо»", "Севастополь", [
        "усадьба родное гнездо", "ресторан гнездо, усадьба родное гнездо",
    ]),
    ("bely-club", "Клуб «Белый»", "Евпатория", ["белый", "ночной клуб белый"]),
    ("btr", "БТР / Бар тяжёлого рока", "Севастополь", [
        "бтр", "бтр / бар тяжелого рока",
    ]),
    ("depo", "Депо", "Симферополь", ["депо", "клуб депо"]),
    ("sev-ckii", "Севастопольский ЦКиИ", "Севастополь", [
        "центр культуры и искусства", "севастопольский цкии",
        # «СЦКИ» и «СЦКИ, ул Ленина, 25» — та же касса на Ленина, 25.
        "сцки", "сцки, ул ленина, 25",
    ]),
    # Телескоп Zeiss-48 стоит в куполе Крымской астрофизической обсерватории —
    # это одна площадка (см. описание телескопа), не два разных места.
    # Адрес «ул. Научная, 46» парсер не отделял от названия, поэтому варианты
    # пришли отдельными карточками.
    ("krymskaya-astrofizicheskaya-observatoriya", "Крымская астрофизическая обсерватория", "Научный", [
        "крымская астрофизическая обсерватория", "телескоп zeiss-48",
        "астрофизическая обсерватория ран",
        "астрофизическая обсерватория ран (научный)",
        "п научный, ул научная, 46", "научный, ул научная, 46",
        "телескоп zeiss-48, ул научная, 46, п научный, бахчисарайский р-н",
    ]),
    # «Круглый зал гостиницы» на территории обсерватории — отдельный зал
    # на ул. Научной, 56; в источниках встречается с адресом и без.
    ("kruglyy-zal-gostinitsy-krao", "Круглый зал гостиницы Крымской астрофизической обсерватории", "Научный", [
        "круглый зал гостиницы крымской астрофизической обсерватории",
        "круглый зал гостиницы крымской астрофизической обсерватории, ул научная, 56, п научный, бахчисарайский р-н",
        "научный, крымская астрофизическая обсерватория, круглый зал гостиницы",
    ]),
    # Пять написаний одного Егоровского зала на ул. Винодела Егорова, 9.
    ("egorovskiy-zal-massandra", "Егоровский зал Центра виноделия «Массандра»", "Ялта", [
        "егоровский зал центра виноделия массандра",
        "егоровский зал винзавода массандра",
        "егоровский зал винодельни массандра",
        "егоровский зал в массандре",
        "центр виноделия массандра, егоровский зал",
    ]),
    # Скельская пещера у села Родниковое (источники: crimea_event/5706,
    # afisha_crimea/9288). Вариант с «с. Родное» — та же пещера.
    ("skelskaya-peschera", "Скельская пещера", "Севастополь", [
        "скельская пещера", "скельская пещера, с. родное", "с. родниковое",
    ]),
    # «Массандра» и «Севастополь Джаз» — судя по описаниям событий, это тот же
    # фестиваль «Массандра(.)Джаз» 27 июня, что и на Винзаводе Массандра в
    # Ялте (у «Массандра» и «Севастополь Джаз» город в источнике, похоже,
    # спутан с городом канала-источника, а не места проведения).
    ("vinzavod-massandra", "Винзавод Массандра", "Ялта", [
        "винзавод массандра", "массандра", "севастополь джаз",
        # «Центр виноделия Массандра» — тот же комплекс на Егорова, 9.
        "центр виноделия массандра",
    ]),
    # Подтверждено пользователем (2026-07-22): «пляж Van Gogh» и «Пляж-кафе Van
    # Gogh, Массандровский пляж» — одно и то же место, разъехались на два имени
    # из-за разных исходных постов. Пересекающиеся диджеи (Martin W., Scream,
    # Kardys) это подтверждают.
    ("plyazh-van-gogh-massandra", "Пляж-кафе Van Gogh, Массандровский пляж", "Ялта", [
        "пляж van gogh", "пляж-кафе van gogh, массандровский пляж",
        "кафе van gogh, массандровский пляж",
    ]),
]

# Старые названия, которые должны оставаться алиасами даже после удаления
# последнего события с таким написанием. Они также сохраняют старые URL.
SLUG_BY_MERGE_GROUP = {"dzhaz-klub-irey-simferopol": "dzhaz-klub-irey-simferopol"}

PERSISTENT_ALIASES_BY_SLUG = {
    "dzhaz-klub-irey-simferopol": {"Симферополь, джаз-клуб «Ирей»"},
    "restoran-u-chernogo-morya": {"Ресто-бар «У Чёрного моря»"},
}

# Строки, которые не являются заведениями (фестивали/организаторы/каналы).
# Им карточка не создаётся, события остаются без ссылки на заведение.
EXCLUDE_KEYS = {
    "скажите джаз", "крым event", "крымские дела", "comedy republic",
    "афиша payberry",
}

MERGE_MAP = {}   # норм-ключ → canon_id
MERGE_META = {}  # canon_id → (name, city)
for cid, nm, ct, keys in MERGE_GROUPS:
    MERGE_META[cid] = (nm, ct)
    for k in keys:
        MERGE_MAP[k] = cid

# Исправления городов, проверенные по адресам площадок. source_city у части
# событий указывает город канала, а не место проведения.
VERIFIED_CITY_BY_SLUG = {
    "moa-rest": "Симферополь",
    "nauchnyy": "Научный",
    "dvorets-dyulber": "Ялта",
    "restoran-motivy": "Симферополь",
    "polyana-vkusov-yarmarochnoe-pole-paniya-park": "Бахчисарайский район",
    "yoga-hall-ashram": "Симферополь",
    "teplo-tvoya-territoriya": "Ялта",
    "krymskiy-respublikanskiy-klinicheskiy-gospital-dlya-veteranov-voyn": "Симферополь",
    "teleskop-zeiss-48-ul-nauchnaya-46-p-nauchnyy-bahchisarayskiy-r-n": "Научный",
    "ekokemp-semena": "Бахчисарайский район",
    "ekokemp-semena-belbekskaya-dolina": "Бахчисарайский район",
    "klubnyy-plyazh-laspi": "Севастополь",
    "kerch-dk-korabel": "Керчь",
    "kz-yubileynyy": "Ялта",
    "tsentr-vinodeliya-massandra": "Ялта",
}
VERIFIED_ADDRESS_BY_SLUG = {
    "sevtyuz-osnovnaya-stsena": "просп. Гагарина, 16",
    "mramornaya-peschera": "Нижнее плато Чатыр-Дага, в 8 км от села Мраморное, Симферопольский район",
    "boombox": "ул. Одесская, 27Б",
    "art-kafe-snezhinka": "ул. Большая Морская, 19",
    "muzykalnoe-uchilische-im-p-i-chaykovskogo": "ул. Набережная имени 60-летия СССР, 31",
    "dzhaz-klub-irey-simferopol": "ул. Ленина, 25",
    "gostinitsa-sevastopol": "проспект Нахимова, 8",
    "dvorets-kultury-i-tvorchestva-chayka": "проспект Айвазовского, 45, корпус 7",
    "buhta-kazachya": "ул. Казачья, 47",
    "simferopol-kofeynya-turgenev": "ул. Аксакова, 1 / ул. Потёмкинская, 11",
    "retrokinoteatr": "ул. Ленина, 35",
    "art-prostranstvo-uyutkompaniya": "ул. Александра Невского, 16/13",
    "dom-dvoryanskogo-sobraniya": "ул. Горького, 10",
    "rok-n-rolschiki-sevastopol": "ул. Ленина, 8",
    "chistye-prudy": "ул. Киевская, 80",
    "dk-korabel": "ул. Орджоникидзе, 88",
    "dk-korabel-kerch": "ул. Орджоникидзе, 88",
    "kruglyy-zal-gostinitsy-krymskoy-astrofizicheskoy-observatorii": "ул. Научная, 56",
    "sevastopolskiy-tskii": "ул. Ленина, 25",
    "restoran-u-chernogo-morya": "ул. Ленина, 8",
    "dom-kultury-korabel": "ул. Орджоникидзе, 88",
    "nasledie": "ул. Гурзуфская, 13",
    "kamelot": "ул. Свердлова, 7",
    "ekokemp-semena": "с. Поляна",
    "ekokemp-semena-belbekskaya-dolina": "с. Поляна",
    "klubnyy-plyazh-laspi": "Ласпи, 20А",
    "otkrytaya-ploschadka-pod-gril-barom-triton": "ул. Ефремова, 38",
    "yaltinskiy-teatr-imeni-a-p-chehova": "ул. Екатерининская, 13",
    "art-kafe-snezhinka-bolshaya-morskaya-19": "ул. Большая Морская, 19",
    "art-prostranstvo-glubina": "ул. Большая Морская, 23",
    "kerch-dk-korabel": "ул. Орджоникидзе, 88",
    "vinodelnya-akchurina": "с. Хмельницкое",
    "bar-pyatnitsa": "ул. Пушкинская, 2А",
    "galereya-iskusstv-mayya": "ул. Пушкинская, 9Б",
    "restoran-barkas-na-parkovoy": "ул. Парковая, 3",
    "bahchisarayskiy-rayonnyy-dom-kultury": "ул. Симферопольская, 15",
    "vinzavod-massandra": "ул. Винодела Егорова, 9",
    "egorovskiy-zal-vinzavoda-massandra": "ул. Винодела Егорова, 9",
    "egorovskiy-zal-tsentra-vinodeliya-massandra": "ул. Винодела Егорова, 9",
    "tsentr-vinodeliya-massandra": "ул. Винодела Егорова, 9",
}

TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def strip_address(venue: str):
    """Отделяет адрес-хвост от названия. Возвращает (name, address|None)."""
    v = venue.strip()
    address = None

    # 1) адрес в скобках, если внутри есть цифра (номер дома) или маркер улицы
    m = re.search(r"\(([^)]+)\)", v)
    if m and (STREET_RE.search(m.group(1)) or re.search(r"\d", m.group(1))):
        address = m.group(1).strip()
        v = (v[: m.start()] + v[m.end():]).strip()

    # 2) разбор по запятым: часть, начинающаяся с улицы/номера — адрес;
    #    часть, равная известному городу — отбрасываем (дублирует source_city)
    parts = [p.strip() for p in v.split(",")]
    name_parts, addr_parts = [parts[0]], []
    for p in parts[1:]:
        if p in KNOWN_CITIES:
            continue
        if STREET_RE.search(p) or ADDR_NUM_RE.search(p):
            addr_parts.append(p)
        elif addr_parts:
            addr_parts.append(p)  # продолжение адреса
        else:
            name_parts.append(p)  # уточнение названия (напр. «Театральный зал»)
    if addr_parts:
        tail = ", ".join(addr_parts)
        address = f"{address}, {tail}" if address else tail

    name = ", ".join(name_parts).strip(" ,")
    return name or venue.strip(), address


def norm_key(name: str) -> str:
    s = name.lower().replace("ё", "е")
    s = re.sub(r"[«»\"“”„'’]", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def slugify(name: str) -> str:
    s = name.lower().replace("ё", "е")
    out = []
    for ch in s:
        if ch in TRANSLIT:
            out.append(TRANSLIT[ch])
        elif ch.isalnum():
            out.append(ch)  # латиница/цифры как есть
        else:
            out.append("-")
    slug = re.sub(r"-+", "-", "".join(out)).strip("-")
    return slug


def addr_from_desc(desc: str):
    if not desc:
        return None
    m = re.search(r"Адрес:\s*([^.\n]+)", desc)
    if m:
        return m.group(1).strip()
    m = re.search(r"на ул\.[^.\n]+", desc)
    if m:
        return m.group(0).strip()
    return None


def needs_desc_update(description, event_count: int, baseline) -> bool:
    """Описание пора переписать: его нет, либо событийная история заметно
    выросла с момента последней ручной правки (процедуру актуализации справочников)."""
    if not description:
        return True
    baseline = baseline or 0
    if baseline <= 0:
        return True
    if event_count - baseline >= 5:
        return True
    if event_count >= baseline * 1.3:
        return True
    return False


def main():
    events = json.load(open(EVENTS_FILE, encoding="utf-8"))
    groups = defaultdict(list)  # key -> list of (event, base_name, addr)

    # Рукописные поля (description/lat/lon) и база отсчёта дрейфа описания
    # переживают пересборку — мерджим по slug, как build_artists.py уже
    # делает для description. Без этого пересборка стирала бы их (см.
    # историю исправления найденного бага).
    # Слаг сам по себе — ненадёжный ключ: часть текущих записей venues.json
    # была вручную подчищена после исходного бутстрапа (например slug
    # «tsarskaya-pristan» вместо сгенерированного заново «bts-tsarskaya-
    # -pristan»), так что пересборка даёт другой slug для того же (name,
    # city). Матчим сначала по slug, а если не нашли — по (name, city).
    prev_by_slug: dict[str, dict] = {}
    prev_by_namecity: dict[tuple, dict] = {}
    if OUT_FILE.exists():
        for prev in json.loads(OUT_FILE.read_text(encoding="utf-8")):
            if prev.get("slug"):
                prev_by_slug[prev["slug"]] = prev
            if prev.get("name"):
                prev_by_namecity[(prev["name"], prev.get("city") or "")] = prev

    for e in events:
        raw = (e.get("venue") or "").strip()
        if not raw:
            continue
        base, addr = strip_address(raw)
        if not addr:
            addr = addr_from_desc(e.get("description") or "")
        key = norm_key(base)
        if key in EXCLUDE_KEYS:
            continue  # фестиваль/организатор — не заведение
        key = MERGE_MAP.get(norm_key(raw), MERGE_MAP.get(key, key))  # полное имя до отсечения адреса
        groups[key].append((e, base, addr))

    venues = []
    slug_seen = {}
    for key, items in groups.items():
        if key in MERGE_META:
            # каноническое имя и город из курируемой карты
            name, city = MERGE_META[key]
        else:
            # каноническое имя — самое частое написание базы
            name = Counter(b for _, b, _ in items).most_common(1)[0][0]
            # город — самый частый непустой
            city = Counter(
                (e.get("source_city") or "") for e, _, _ in items if e.get("source_city")
            ).most_common(1)
            city = city[0][0] if city else ""
        # адрес — первый найденный
        address = next((a for _, _, a in items if a), "")
        # алиасы — варианты из событий и проверенные исторические названия
        aliases = {(e.get("venue") or "").strip() for e, _, _ in items}

        slug = SLUG_BY_MERGE_GROUP.get(key, slugify(name))
        if slug in slug_seen:  # разрулим коллизии слагов
            slug = f"{slug}-{slugify(city) or len(venues)}"
        slug_seen[slug] = True
        aliases = sorted(aliases | PERSISTENT_ALIASES_BY_SLUG.get(slug, set()))
        city = VERIFIED_CITY_BY_SLUG.get(slug, city)
        address = VERIFIED_ADDRESS_BY_SLUG.get(slug, address)

        event_count = len(items)
        prev = prev_by_slug.get(slug) or prev_by_namecity.get((name, city)) or {}
        description = prev.get("description")
        baseline = prev.get("desc_baseline_count")
        if description and baseline is None:
            # первый прогон после фикса — база отсчёта - это то, что было
            # в файле до пересборки (процедуру актуализации справочников)
            baseline = prev.get("event_count") or event_count
        elif not description:
            baseline = 0

        venues.append({
            "slug": slug,
            "name": name,
            "city": city,
            "address": address,
            "event_count": event_count,
            "aliases": aliases,
            "description": description,
            "desc_baseline_count": baseline,
            **{key: prev[key] for key in ("description_sources", "description_checked_at")
               if key in prev},
            "lat": prev.get("lat"),
            "lon": prev.get("lon"),
        })

    venues.sort(key=lambda v: -v["event_count"])
    json.dump(venues, open(OUT_FILE, "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)

    # ── отчёт ────────────────────────────────────────────────────────────
    with_addr = [v for v in venues if v["address"]]
    print(f"Заведений: {len(venues)}  (было уникальных строк: "
          f"{len({(e.get('venue') or '') for e in events if e.get('venue')})})")
    print(f"С адресом: {len(with_addr)},  только город: {len(venues) - len(with_addr)}")
    print("\nС адресом:")
    for v in with_addr:
        print(f"  • {v['name']} — {v['address']} ({v['city']})")

    # требует обновления описания (нет описания либо заметный дрейф event_count)
    stale = [v for v in venues
             if needs_desc_update(v["description"], v["event_count"], v["desc_baseline_count"])]
    print(f"\nТребует обновления описания ({len(stale)}):")
    for v in sorted(stale, key=lambda v: -v["event_count"]):
        state = "нет описания" if not v["description"] else (
            f"было {v['desc_baseline_count']} → стало {v['event_count']}"
        )
        print(f"  • {v['name']} ({v['city']}) — {state}")

    # подозрения на дубли (похожие ключи в одном городе)
    print("\nВозможные дубли (проверить вручную):")
    keys = [(v["name"], v["city"], norm_key(v["name"])) for v in venues]
    shown = set()
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            n1, c1, k1 = keys[i]
            n2, c2, k2 = keys[j]
            r = difflib.SequenceMatcher(None, k1, k2).ratio()
            if r >= 0.62 and (i, j) not in shown:
                shown.add((i, j))
                print(f"  ? «{n1}» ({c1})  ≈  «{n2}» ({c2})   [{r:.2f}]")


if __name__ == "__main__":
    main()
