from pathlib import Path

from PIL import Image

from scripts.make_event_cover import clear_generated, fill_missing


def test_generated_cover_lifecycle(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    event = dict(date="2027-01-01", artist="Джазовый пикник", venue="Клуб", time="19:00")
    args = ([event], event["date"], "images/events")
    fill_missing(*args)
    path = Path(event["image"].lstrip("/"))
    with Image.open(path) as poster:
        assert poster.size == (900, 1200)
        poster.verify()
    stamp = path.stat().st_mtime_ns
    clear_generated(*args)
    assert event["image"] is None
    fill_missing(*args)
    assert path.stat().st_mtime_ns == stamp
    event["time"] = "20:00"
    clear_generated(*args)
    fill_missing(*args)
    assert event["image"] != "/" + str(path)
    event["images"] = [event["image"], "/real.jpg"]
    clear_generated(*args)
    fill_missing(*args)
    assert event["image"] == "/real.jpg"
    assert event["images"] == ["/real.jpg"]


def test_preserve_existing_and_archive(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    events = [dict(date="2027-01-01", image="/original.jpg"),
              dict(date="2026-01-01"), dict(date="2027-01-01", image_locked=True)]
    original = [e.copy() for e in events]
    clear_generated(events, "2027-01-01", "images/events")
    fill_missing(events, "2027-01-01", "images/events")
    assert events == original
    assert not list(tmp_path.iterdir())


def test_parser_publishes_cover_for_new_event(tmp_path, monkeypatch):
    import json
    import parser

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(parser, "load_channels", lambda: ([], [], [], []))
    for source in ("process_denys_karlov", "process_krim_gf", "process_sckii",
                   "process_sevastopol_venues", "process_kassa24"):
        monkeypatch.setattr(parser, source, lambda *args, **kwargs: None)
    monkeypatch.setattr(parser, "recheck_published_telegram_sources", lambda *_: [])
    monkeypatch.setattr(parser, "process_afisha_ru", lambda *args: None)
    monkeypatch.setattr(parser, "process_afisha_goroda", lambda *args: None)
    monkeypatch.setattr(parser, "_redistribute_images", lambda events: 0)
    monkeypatch.setattr(parser, "moscow_today", lambda: "2026-12-18")
    event = dict(id="d532c4ef", date="2026-12-18", time="21:00", artist="Проект С",
                 source_city="Севастополь", venue="Рок-н-рольщики (Севастополь)",
                 description="Группа Проект С сыграет живой концерт рок-н-ролла.",
                 source_url="https://t.me/rocknroll_92/8089", event_type="концерт",
                 source_channel="rocknroll_92")
    monkeypatch.setattr(parser, "process_yandex_afisha",
                        lambda events, *_: events.append(event.copy()))
    parser.main()
    published, = json.loads(Path("events.json").read_text())
    assert published["image"].startswith("/images/events/auto-")
    assert Path(published["image"].lstrip("/")).is_file()

    original = Path("images/events/original.jpg")
    Image.new("RGB", (900, 1200)).save(original)
    event["image"] = "/" + original.as_posix()
    parser.main()
    updated, = json.loads(Path("events.json").read_text())
    assert updated["image"] == event["image"]


def test_coast_template_with_time_range(tmp_path, monkeypatch):
    from scripts import make_event_cover as covers

    event = dict(date="2027-01-01", artist="Оркестр при свечах", time="18:00–22:00")
    first = covers.make_cover(event, tmp_path)
    with Image.open(first) as poster:
        assert poster.getpixel((20, 20))[0] > 240
        assert poster.getpixel((20, 1190))[0] < 60
    monkeypatch.setattr(covers, "TEMPLATE_VERSION", "next")
    assert covers.make_cover(event, tmp_path) != first


def test_square_cover_for_homepage(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    event = dict(date="2027-01-01", artist="Группа «Грань»", time="21:00")
    fill_missing([event], event["date"], "images/events")
    poster = Path(event["image"].lstrip("/"))
    with Image.open(poster.with_suffix(".square.jpg")) as thumbnail:
        assert thumbnail.size == (900, 900)
    assert "images" not in event
