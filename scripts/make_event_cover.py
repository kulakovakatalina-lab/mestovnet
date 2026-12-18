"""Создаёт подписанную текстовую обложку сайта из проверенных данных карточки."""
import argparse
import re
from datetime import date
import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня",
          "июля", "августа", "сентября", "октября", "ноября", "декабря"]


def clear_generated(events, today, directory):
    # При следующем сборе автопостер не должен участвовать в склейке
    # или мешать восстановлению настоящей афиши из альбома.
    prefix = f"/{directory}/auto-"
    for event in events:
        if (event.get("date") or "") < today or event.get("image_locked"):
            continue
        if str(event.get("image")).startswith(prefix):
            event["image"] = None
        if event.get("images"):
            event["images"] = [p for p in event["images"]
                               if not str(p).startswith(prefix)] or None


def _render(title, day, details, city, venue, address):
    font_path = next((p for p in FONT_CANDIDATES if Path(p).is_file()), "DejaVuSans-Bold.ttf")
    gold = "#ffd76b"
    poster = Image.new("RGB", (900, 1200), "#15181d")
    draw = ImageDraw.Draw(poster)
    draw.rectangle((0, 0, 899, 20), gold)
    draw.line((64, 906, 836, 906), "#535961", width=2)

    def label(value, y, size, color="white", lines=1):
        if not value:
            return
        for points in range(size, 19, -2):
            font = ImageFont.truetype(font_path, points)
            rows = [""]
            for word in value.split():
                candidate = (rows[-1] + " " + word).strip()
                if font.getlength(candidate) <= 772:
                    rows[-1] = candidate
                else:
                    rows.append(word)
            if len(rows) <= lines and all(font.getlength(row) <= 772 for row in rows):
                break
        else:
            row = value[:100]
            while font.getlength(row + "…") > 772:
                row = row[:-1]
            rows = [row + "…"]
        for row in rows:
            draw.text((64, y), row, font=font, fill=color, anchor="lt")
            y += int(points * 1.15)

    label("МЕСТОВ.НЕТ", 77, 38, gold)
    label("Обложка сайта", 129, 24, "#a9b0ba")
    label(day, 269, 54)
    label(details, 344, 36, gold)
    label(title, 512, 78, lines=4)
    label(city, 953, 38, gold)
    label(venue, 1014, 30, lines=2)
    label(address, 1092, 28, "#c6ccd1", lines=3)
    return poster



def make_cover(event, output_dir, prefix=""):
    title = event.get("artist") or event.get("event_type") or "Концерт"
    title = re.sub(r"^группа\s+(?=«)", "", title, flags=re.I)
    when = date.fromisoformat(event["date"])
    day = f"{when.day} {MONTHS[when.month - 1]}"
    details = str(when.year)
    if event.get("time"):
        details += " · " + event["time"]
    venue = event.get("venue") or ""
    registry = Path("venues.json")
    venues = json.loads(registry.read_text(encoding="utf-8")) if registry.exists() else []
    address = next((v.get("address") for v in venues
                    if venue in [v["name"], *v.get("aliases", [])]), None)
    fields = (title, day, details, event.get("source_city") or "", venue, address or "")
    key = hashlib.sha256("\0".join(fields).encode()).hexdigest()[:32]
    path = output_dir / f"{prefix}{key}.jpg"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        _render(*fields).save(path, quality=94, optimize=True)
    return path


def fill_missing(events, today, directory):
    for event in events:
        if (event.get("date") or "") < today or event.get("image") or event.get("image_locked"):
            continue
        if event.get("images"):
            event["image"] = event["images"][0]
            continue
        path = make_cover(event, Path(directory), prefix="auto-")
        event["image"] = "/" + path.as_posix()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event_id")
    args = parser.parse_args()
    event = next(e for e in json.loads(Path("events.json").read_text()) if e["id"] == args.event_id)
    print(make_cover(event, Path("images/events")))
