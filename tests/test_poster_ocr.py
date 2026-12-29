"""Одиночный постер читается отдельно от чужих анонсов в батче."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

import parser


URL = "https://t.me/hp_band/102"
POST = {"url": URL, "date": "2026-12-09T08:47:43+00:00", "text": "Погнали…",
        "image": "https://example.org/poster.jpg", "images": None}
CHANNEL = {"username": "hp_band", "title": "HP Band", "city": "Крым", "type": "artist"}
OCR = "26 ДЕКАБРЯ 21:00 Рок-н-рольщики Вокально-инструментальный дуэт Хай’Петри Севастополь"
SHOW = {"date": "2026-12-26", "time": "21:00", "artist": "Хай’Петри",
        "venue": "Рок-н-рольщики (Севастополь)", "city": "Севастополь",
        "description": "Концерт вокально-инструментального дуэта Хай’Петри."}


@pytest.fixture
def image(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(parser, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(parser, "moscow_today", lambda: "2026-12-13")
    path = Path("images/events/poster.jpg")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"poster")
    monkeypatch.setattr(parser, "download_image", lambda url: "/" + str(path))
    monkeypatch.setattr(parser, "_call_llm", lambda *a: pytest.fail("unexpected model call"))
    return path


def parse(post):
    result = []
    parser.process_channels([CHANNEL], result, lambda channel: [post])
    return result


@pytest.mark.parametrize("caption", ["Погнали…", ""])
def test_short_caption_or_no_text_uses_own_poster_before_model(monkeypatch, image, caption):
    monkeypatch.setattr(parser, "_ocr_image_text", lambda _: OCR)
    def model(prompt):
        assert OCR in prompt
        return json.dumps([SHOW])
    monkeypatch.setattr(parser, "_call_llm", model)
    event, = parse({**POST, "text": caption})
    assert (event["source_url"], event["date"], event["time"]) == (URL, "2026-12-26", "21:00")
    assert event["venue"] == SHOW["venue"]
    assert event["source_city"] == "Севастополь"
    assert event["image"] == "/" + str(image)


def test_poster_cache_is_scoped_to_photo_caption_and_url(monkeypatch, image):
    ocr = Mock(return_value=OCR)
    model = Mock(return_value=json.dumps([SHOW]))
    monkeypatch.setattr(parser, "_ocr_image_text", ocr)
    monkeypatch.setattr(parser, "_call_llm", model)
    parse(POST)
    parse(POST)
    assert ocr.call_count == model.call_count == 1
    image.write_bytes(b"new")
    parse(POST)
    parse({**POST, "text": "До встречи!"})
    parse({**POST, "url": "https://t.me/hp_band/103"})
    assert ocr.call_count == model.call_count == 4


def test_missed_batch_can_recover_one_photo(monkeypatch, image):
    monkeypatch.setattr(parser, "_ocr_image_text", lambda _: OCR)
    monkeypatch.setattr(parser, "extract_events_batch", lambda *args: {})
    monkeypatch.setattr(parser, "_call_llm", lambda prompt: json.dumps([SHOW]))
    assert len(parse({**POST, "text": "Выступаем в новом составе, все подробности на афише!"})) == 1


@pytest.mark.parametrize("change", [{"artist": None}, {"city": None, "venue": "HP Band"},
                                    {"venue": None}, {"date": "2027-12-26"}, {"time": "18:00"}])
def test_unconfirmed_poster_goes_to_announcement_check(monkeypatch, image, capsys, change):
    monkeypatch.setattr(parser, "_ocr_image_text", lambda _: OCR)
    monkeypatch.setattr(parser, "_call_llm", lambda prompt: json.dumps([{**SHOW, **change}]))
    assert parse(POST) == []
    assert "Проверить анонс: " + URL in capsys.readouterr().out


@pytest.mark.parametrize("issue", [FileNotFoundError(), subprocess.TimeoutExpired("tesseract", 25)])
def test_missing_or_hung_tesseract_does_not_break_feed(monkeypatch, image, issue):
    monkeypatch.setattr(parser.subprocess, "run", Mock(side_effect=issue))
    assert parse({**POST, "text": ""}) == []


def test_error_and_photo_report_do_not_trigger_poster_retry(monkeypatch, image):
    monkeypatch.setattr(parser.subprocess, "run", Mock(return_value=Mock(returncode=1, stdout=OCR)))
    assert parse({**POST, "text": ""}) == []
    monkeypatch.setattr(parser, "_ocr_image_text", lambda _: OCR.replace("26", "08"))
    assert parse({**POST, "text": ""}) == []
    monkeypatch.setattr(parser, "extract_events_batch", lambda *args: {})
    monkeypatch.setattr(parser, "_ocr_image_text", lambda _: pytest.fail("photo report"))
    assert parse({**POST, "text": "Фотоотчёт. Как это было!"}) == []


def test_photo_only_is_read_on_both_telegram_paths(monkeypatch):
    stamp = datetime.now(timezone.utc).isoformat()
    html = f"""<div class="tgme_widget_message" data-post="hp_band/102">
    <time datetime="{stamp}"></time>
    <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://example.org/poster.jpg')"></a>
    </div><div class="tgme_widget_message" data-post="hp_band/103"><time datetime="{stamp}"></time></div>"""
    monkeypatch.setattr(parser.httpx, "get", lambda *a, **k: Mock(text=html))
    post, = parser.fetch_posts("hp_band", 14)
    assert post["text"] == "" and post["image"] == POST["image"]
    assert parser.fetch_telegram_post(URL)["image"] == POST["image"]


def test_poster_cannot_rewrite_already_published_source():
    current = {**SHOW, "source_url": URL, "image_locked": True}
    candidate = {**current, "description": "Результат OCR", "_poster_extracted": True}
    assert parser.filter_new_live_music([candidate], [current]) == ([], [])


def test_unreadable_real_hai_petri_ocr_requests_review(monkeypatch, image, capsys):
    monkeypatch.setattr(parser, "_ocr_image_text", lambda _: "7 ДЕКАБРЯ\n | 2.00\n ЛЬНЫЙ ДУЭТ\n СЕВАСТОПОЛЬ")
    assert parse({**POST, "text": ""}) == []
    assert "Проверить анонс: " + URL in capsys.readouterr().out


def test_vk_schedule_keeps_artist_and_time_with_their_date():
    poster = """30.12. Репетиция Нового года, 19:00
02.01. Дуэт Хай’Петри, 21:00
03.01. Квартирник, 19:00"""
    concert = dict(SHOW, date="2026-12-30")
    assert parser._poster_schedule_conflicts(concert, poster)
    concert = dict(concert, source_url="https://vk.com/wall-233167471_1273")
    parser.apply_source_corrections(concert)
    assert concert["date"] == "2027-01-02"
    assert not parser._poster_schedule_conflicts(concert, poster)
