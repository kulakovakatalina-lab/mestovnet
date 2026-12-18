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


TEMPLATE_VERSION = "coast-1"
PAPER = "#fff8e9"
INK = "#10284c"
BLUE = "#1859cb"
ORANGE = "#ff4921"


def _coast():
    """Панорама для нижнего края афиши."""
    scene = Image.new("RGB", (1800, 800), PAPER)
    draw = ImageDraw.Draw(scene)

    def shape(color, *points):
        draw.polygon([(x * 2, y * 2) for x, y in points], fill=color)

    def circle(x, y, r, color, width=0):
        box = ((x-r)*2, (y-r)*2, (x+r)*2, (y+r)*2)
        draw.ellipse(box, fill=None if width else color, outline=color, width=width*2)

    # Солнце-пластинка
    circle(587, 196, 176, ORANGE)
    for radius in (78, 85, 92, 116, 123, 130, 151, 158, 165):
        circle(587, 196, radius, "#ff8c50", 2)
    circle(587, 196, 56, "#ffcb56")
    circle(587, 196, 10, PAPER)
    for x, y, size in [(289, 71, 27), (347, 47, 17), (365, 99, 14)]:
        shape(INK, (x-size, y), (x-7, y+3), (x, y+8), (x+7, y+1),
              (x+size, y-5), (x+8, y+6), (x, y+17), (x-9, y+8))

    shape("#92c6f5", (0, 150), (91, 131), (137, 148), (220, 115), (280, 161),
          (332, 171), (402, 212), (490, 237), (0, 250))
    shape("#92c6f5", (665, 243), (749, 203), (805, 190), (855, 142), (900, 118), (900, 245))
    shape("#4594ed", (0, 236), (900, 236), (900, 400), (0, 400))
    shape(BLUE, (0, 79), (68, 107), (121, 106), (165, 133), (191, 176),
          (249, 183), (293, 217), (366, 232), (420, 260), (0, 270))
    shape(BLUE, (900, 161), (835, 212), (805, 215), (782, 238), (699, 255), (900, 264))
    for i, width in enumerate((193, 124, 169, 80, 120, 71, 96, 42, 63, 24)):
        x, y = 587 + (i % 3 - 1) * 13, 238 + i * 12
        shape("#ffcf70", (x-width//2, y), (x+width//2, y), (x+width//3, y+5), (x-width//3, y+5))
    for x, y, w in [(145, 283, 179), (385, 299, 67), (645, 315, 124), (220, 346, 167), (480, 372, 213)]:
        shape(PAPER, (x, y), (x+w, y), (x+w//2, y+3))
    shape(PAPER, (392, 215), (392, 311), (338, 311))
    shape(PAPER, (398, 243), (398, 311), (431, 311))
    shape(INK, (332, 317), (437, 317), (416, 330), (348, 330))
    shape(BLUE, (0, 351), (340, 379), (691, 362), (900, 333), (900, 400), (0, 400))
    shape(INK, (0, 212), (87, 255), (141, 320), (188, 331), (264, 380),
          (390, 400), (0, 400))
    shape(INK, (900, 261), (802, 317), (748, 368), (655, 400), (900, 400))
    for x, y, h, w in [(48, 25, 270, 25), (104, 100, 210, 19), (150, 204, 148, 14),
                       (802, 198, 155, 15), (856, 80, 230, 23), (895, 136, 170, 15)]:
        shape(INK, (x, y), (x+w*.64, y+h*.24), (x+w, y+h*.7), (x+w*.5, y+h),
              (x-w*.6, y+h), (x-w, y+h*.68), (x-w*.55, y+h*.29))
    return scene.resize((900, 400), Image.Resampling.LANCZOS)


def _render(title, day, details, city, venue, address, *, square=False):
    font_path = next((p for p in FONT_CANDIDATES if Path(p).is_file()), "DejaVuSans-Bold.ttf")
    poster = Image.new("RGB", (900, 900 if square else 1200), PAPER)
    poster.paste(_coast(), (0, 554 if square else 834))
    draw = ImageDraw.Draw(poster)

    def face(size):
        return ImageFont.truetype(font_path, size)

    with Image.open(Path(__file__).resolve().parents[1] / "images/fav.png") as icon:
        logo = icon.convert("RGBA").resize((88, 69), Image.Resampling.LANCZOS)
        poster.paste(logo, (54, 51), logo)
    brand = face(49)
    draw.text((157, 103), "местов", font=brand, fill=INK, anchor="ls")
    draw.text((157 + brand.getlength("местов"), 103), ".нет", font=brand, fill=BLUE, anchor="ls")
    year, _, clock = details.partition(" · ")
    draw.text((842, 101), year, font=face(35), fill=INK, anchor="rs")
    draw.line((58, 158, 842, 158), INK, 3)

    def block(value, center, maximum, height, color, width=784):
        if not value:
            return
        for size in range(maximum, 17, -2):
            font = face(size)
            rows = [""]
            for word in value.split():
                trial = (rows[-1] + " " + word).strip()
                if font.getlength(trial) <= width:
                    rows[-1] = trial
                else:
                    rows.append(word)
            if len(rows)*size <= height and all(font.getlength(row) <= width for row in rows):
                break
        else:
            row = value[:110]
            while font.getlength(row + "…") > width:
                row = row[:-1]
            rows = [row + "…"]
        text = "\n".join(rows)
        spacing = int(size * .08)
        box = draw.multiline_textbbox((0, 0), text, font=font, spacing=spacing)
        draw.multiline_text((56, center - (box[1]+box[3])/2), text,
                            font=font, spacing=spacing, fill=color)

    block(day, 237, 64, 70, BLUE, 545)
    if clock:
        draw.rounded_rectangle((632, 193, 842, 281), radius=44, fill=BLUE)
        clock_font = next((face(size) for size in range(49, 11, -1)
                          if face(size).getlength(clock) <= 182), face(12))
        draw.text((737, 235), clock, font=clock_font, fill="white", anchor="mm")
    if square:
        block(title, 437, 146, 242, INK)
        return poster
    block(title, 464, 154, 304, INK)
    draw.line((58, 645, 842, 645), INK, 3)
    block(city, 695, 42, 48, BLUE)
    block(venue.removesuffix(f" ({city})"), 756, 36, 68, INK)
    block(address, 818, 26, 34, INK)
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
    key = hashlib.sha256("\0".join((TEMPLATE_VERSION, *fields)).encode()).hexdigest()[:32]
    path = output_dir / f"{prefix}{key}.jpg"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        _render(*fields).save(path, quality=94, optimize=True)
    if prefix == "auto-":
        thumbnail = path.with_suffix(".square.jpg")
        if not thumbnail.exists():
            _render(*fields, square=True).save(thumbnail, quality=94, optimize=True)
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
