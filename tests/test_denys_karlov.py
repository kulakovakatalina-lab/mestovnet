import copy
from datetime import date
import pytest
from fetch_denys_karlov import check_calendar, parse_calendar, process_denys_karlov

HTML = '<div class="t-rec" id="rec1">19 декабря в 18:00 Солисты «Новой гармонии»</div>'
OLD = dict(id="keep", date="2026-12-19", time="18:00", artist="Проверенное имя",
           source_url="https://denyskarlov.com/#rec1", description="Проверенный текст")

def test_yearless_known_calendar_is_read_only():
    old = [copy.deepcopy(OLD)]
    before = copy.deepcopy(old)
    result = check_calendar(HTML, old, today=date(2026,12,14))
    assert result["matched_ids"] == ["keep"]
    assert result["warnings"] == []
    assert result["cards"][0]["year"] is None
    assert old == before

@pytest.mark.parametrize("replacement", ["19 декабря в 19:00", "20 декабря в 18:00",
                                         "19 декабря 2027 года в 18:00"])
def test_changed_slot_is_a_warning_not_an_update(replacement):
    result = check_calendar(HTML.replace("19 декабря в 18:00", replacement), [OLD],
                            today=date(2026,12,14))
    assert not result["matched_ids"]
    assert "расхождение с keep" in result["warnings"][0]
    assert OLD["date"] == "2026-12-19"

def test_new_yearless_slot_is_never_assigned_a_year():
    result = check_calendar(HTML, [], today=date(2026,12,14))
    assert not result["matched_ids"]
    assert result["cards"][0]["year"] is None
    assert "год и сеанс требуют подтверждения" in result["warnings"][0]

def test_missing_program_is_not_cancelled_and_parse_failure_is_visible():
    html = HTML.replace('id="rec1"', 'id="rec2"')
    result = check_calendar(html, [OLD], today=date(2026,12,14))
    assert any("исчезновение не считается отменой" in w for w in result["warnings"])
    with pytest.raises(ValueError):
        parse_calendar("<html>редизайн</html>")
    stats = {}
    warnings = process_denys_karlov([OLD], stats, fetch_html=lambda _: "<html>редизайн</html>")
    assert warnings and stats["denys_karlov"]["posts"] == 0

def test_past_calendar_is_not_promoted_to_current_year():
    archived = dict(OLD, date="2025-12-19")
    result = check_calendar(HTML, [archived], today=date(2026,12,14))
    assert not result["matched_ids"]
    assert result["warnings"]


def test_out_of_window_yearless_record_does_not_create_noise():
    result = check_calendar(HTML.replace("19 декабря", "24 июня"), [], today=date(2026,12,14))
    assert not result["warnings"]
    assert not result["matched_ids"]
    changed = check_calendar(HTML.replace("19 декабря", "24 июня"), [OLD], today=date(2026,12,14))
    assert any("расхождение" in w for w in changed["warnings"])
