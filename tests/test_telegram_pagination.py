from datetime import datetime, timezone
from html import escape

import httpx
import pytest

import parser


BASE = "https://t.me/s/ExampleClub"


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        value = cls(2026, 12, 14, 12, tzinfo=timezone.utc)
        return value.astimezone(tz) if tz else value.replace(tzinfo=None)


def message(number, stamp, text="", images=(), handle="ExampleClub"):
    photos = "".join(
        f'''<a class="tgme_widget_message_photo_wrap" style="background-image:url('{image}')"></a>'''
        for image in images
    )
    caption = f'<div class="tgme_widget_message_text">{text}</div>' if text else ""
    return (f'<article class="tgme_widget_message" data-post="{handle}/{number}">'
            f'<div class="tgme_widget_message_date"><time datetime="{stamp}"></time></div>'
            f'{photos}{caption}</article>')


def older(cursor, href=None, data_before=None):
    if href is None:
        href = f"/s/ExampleClub?before={cursor}"
    return (f'<a class="tme_messages_more js-messages_more" href="{escape(href, quote=True)}"'
            f' data-before="{data_before if data_before is not None else cursor}">Older</a>')


@pytest.fixture
def get_pages(monkeypatch):
    monkeypatch.setattr(parser, "datetime", Clock)

    def prepare(pages):
        calls = []

        def get(url, **kwargs):
            calls.append(url)
            assert kwargs["follow_redirects"] is (url == BASE)
            status, text = pages[url] if isinstance(pages[url], tuple) else (200, pages[url])
            return httpx.Response(status, text=text, request=httpx.Request("GET", url))

        monkeypatch.setattr(parser.httpx, "get", get)
        return calls

    return prepare


def test_reads_more_pages_as_albums_reduce_initial_page_and_stops_before_window(get_pages):
    image_a, image_b, image_c = (f'https://example.com/{item}.jpg' for item in "abc")
    pages = {
        BASE: older(7) + message(7, "2026-12-12T10:00:00+00:00", images=[image_b, image_c])
        + message(10, "2026-12-13T10:00:00+00:00", images=[image_a]),
        BASE + "?before=7": older(2, href="https://t.me/s/exampleclub?before=2")
        + message(2, "2026-12-01T10:00:00+00:00", "Концерт")
        + message(7, "2026-12-12T10:00:00+00:00", "Афиша с подписью", [image_b], handle="exampleclub"),
        BASE + "?before=2": older(1)
        + message(1, "2026-11-30T11:59:59+00:00", "Прошедшая публикация"),
    }
    calls = get_pages(pages)

    posts = parser.fetch_posts("ExampleClub", 14)

    assert calls == list(pages)
    assert [p["url"] for p in posts] == [f"https://t.me/ExampleClub/{n}" for n in (2, 7, 10)]
    assert posts[0]["text"] == "Концерт"
    assert posts[1]["text"] == "Афиша с подписью"
    assert posts[1]["images"] == [image_b, image_c]
    assert posts[2]["text"] == "" and posts[2]["image"] == image_a
    assert posts[2]["images"] is None


def test_keeps_exact_boundary_and_stops_without_next_link(get_pages):
    pages = {
        BASE: older(7) + message(7, "2026-12-05T10:00:00+00:00", "Свежее"),
        BASE + "?before=7": message(5, "2026-11-30T12:00:00+00:00", "Граница")
        + '<a class="tme_messages_more js-messages_more" href="/s/ExampleClub?after=6" data-after="6">'
        'Newer</a>',
    }
    calls = get_pages(pages)
    assert [p["text"] for p in parser.fetch_posts("ExampleClub", 14)] == ["Граница", "Свежее"]
    assert calls == list(pages)


@pytest.mark.parametrize("href,data_before", [
    ("/s/OtherClub?before=7", None),
    ("https://example.com/s/ExampleClub?before=7", None),
    ("//t.me@foreign.example/s/ExampleClub?before=7", None),
    ("/s/ExampleClub?before=7&before=6", None),
    ("/s/ExampleClub?before=7", 6),
])
def test_bad_next_link_is_source_error_without_outgoing_request(get_pages, href, data_before):
    calls = get_pages({BASE: older(7, href=href, data_before=data_before)
                       + message(7, "2026-12-13T10:00:00+00:00", "Концерт")})
    with pytest.raises(ValueError, match="некорректная ссылка"):
        parser.fetch_posts("ExampleClub", 14)
    assert calls == [BASE]


@pytest.mark.parametrize("cursor", [7, 8])
def test_repeated_or_increasing_cursor_is_source_error(get_pages, cursor):
    body = message(7, "2026-12-13T10:00:00+00:00", "Концерт")
    pages = {BASE: older(7) + body, BASE + "?before=7": older(cursor) + body}
    calls = get_pages(pages)
    with pytest.raises(ValueError, match="некорректная ссылка"):
        parser.fetch_posts("ExampleClub", 14)
    assert calls == list(pages)


def test_hits_cap_as_source_error(get_pages, monkeypatch):
    monkeypatch.setattr(parser, "_MAX_TELEGRAM_FEED_PAGES", 1)
    get_pages({BASE: older(7) + message(7, "2026-12-13T10:00:00+00:00", "Концерт")})
    with pytest.raises(ValueError, match="достигнут лимит 1 страниц"):
        parser.fetch_posts("ExampleClub", 14)


def test_http_error_on_second_page_is_not_treated_as_complete(get_pages):
    pages = {BASE: older(7) + message(7, "2026-12-13T10:00:00+00:00", "Концерт"),
             BASE + "?before=7": (503, "")}
    get_pages(pages)
    with pytest.raises(httpx.HTTPStatusError):
        parser.fetch_posts("ExampleClub", 14)


def test_preserves_existing_scope_for_unlabeled_albums(get_pages):
    get_pages({BASE: message(7, "2026-12-13T10:00:00+00:00", images=[
        "https://example.com/a.jpg", "https://example.com/b.jpg"])})
    assert parser.fetch_posts("ExampleClub", 14) == []


def test_old_pinned_message_does_not_stop_a_page_with_timely_posts(get_pages):
    pages = {
        BASE: older(7) + message(1, "2026-10-25T10:00:00+00:00", "Старое закреплённое")
        + message(7, "2026-12-13T10:00:00+00:00", "Анонс"),
        BASE + "?before=7": message(6, "2026-12-12T10:00:00+00:00", "Другой анонс"),
    }
    calls = get_pages(pages)
    assert [post["text"] for post in parser.fetch_posts("ExampleClub", 14)] == ["Другой анонс", "Анонс"]
    assert calls == list(pages)
