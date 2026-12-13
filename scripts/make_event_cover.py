"""Создаёт подписанную текстовую обложку сайта из проверенных данных карточки."""
import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня",
          "июля", "августа", "сентября", "октября", "ноября", "декабря"]


def make_cover(event, output_dir):
    font_path = next((p for p in FONT_CANDIDATES if Path(p).is_file()), None)
    if not font_path:
        raise RuntimeError("Нужен шрифт DejaVu Sans или Arial с кириллицей")
    canvas = Image.new("RGB", (900, 1200), "#15191d")
    draw = ImageDraw.Draw(canvas)
    accent = "#ffd76a"
    def font(size):
        return ImageFont.truetype(font_path, size)
    draw.rectangle((0, 0, 900, 20), fill=accent)
    draw.text((64, 69), "МЕСТОВ.НЕТ", font=font(38), fill=accent)
    draw.text((64, 126), "Обложка сайта", font=font(24), fill="#a9b1b8")
    year, month, day = map(int, event["date"].split("-"))
    draw.text((64, 260), f"{day} {MONTHS[month-1]}", font=font(55), fill="white")
    draw.text((64, 337), f"{year} · {event['time']}", font=font(37), fill=accent)
    name = event["artist"].replace("Группа «", "«")
    lines, line = [], ""
    for word in name.split():
        trial = (line + " " + word).strip()
        if draw.textbbox((0, 0), trial, font=font(76))[2] > 770:
            lines.append(line)
            line = word
        else:
            line = trial
    if line:
        lines.append(line)
    if len(lines) > 3:
        raise ValueError("Название требует отдельной вёрстки")
    for number, line in enumerate(lines):
        draw.text((64, 498 + number * 96), line, font=font(76), fill="white")
    draw.line((64, 906, 836, 906), fill="#515960", width=2)
    draw.text((64, 946), event["source_city"], font=font(37), fill=accent)
    draw.text((64, 1008), event["venue"], font=font(30), fill="white")
    venues = json.loads(Path("venues.json").read_text())
    venue = next((v for v in venues if event["venue"] in [v["name"], *v.get("aliases", [])]), {})
    address = venue.get("address") or ""
    if address:
        draw.text((64, 1065), address, font=font(30), fill="#c6ccd1")
    digest = hashlib.sha256(canvas.tobytes()).hexdigest()[:32]
    path = output_dir / (digest + ".jpg")
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, quality=94)
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event_id")
    args = parser.parse_args()
    event = next(e for e in json.loads(Path("events.json").read_text()) if e["id"] == args.event_id)
    print(make_cover(event, Path("images/events")))
