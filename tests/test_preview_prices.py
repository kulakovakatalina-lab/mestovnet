"""Price previews must not replace the terms on the event itself."""
import json
import shutil
import subprocess

import pytest

from generate_pages import make_jsonld_events, preview_price, preview_price_js, render_card


FESTIVAL = "1 500 ₽ до 31 декабря, 2 000 ₽ до 6 января, 2 500 ₽ в день фестиваля"
CASES = [
    (FESTIVAL, "от 1 500 ₽"),
    ("1 500 ₽ для взрослых, 900 ₽ для детей 6–14 лет", "от 900 ₽"),
    ("6–7 января 1 500 ₽, 8 января 2 000 ₽", "от 1 500 ₽"),
    ("1000–2000 ₽ и 3000–4000 ₽", "1000–2000 ₽ и 3000–4000 ₽"),
    ("1 000 ₽ — 2 000 ₽ или 3 000 ₽", "1 000 ₽ — 2 000 ₽ или 3 000 ₽"),
    ("1 000–2 000 руб., 3000 руб.", "1 000–2 000 руб., 3000 руб."),
    ("2 500 руб. до 07.01, 1 200 рублей до 31.12", "от 1 200 ₽"),
    ("10 000 ₽ для взрослых, 7 000 ₽ для детей до 11 лет", "от 7 000 ₽"),
    ("от 800 ₽", "от 800 ₽"),
    ("1 500 ₽ до 31 декабря", "1 500 ₽ до 31 декабря"),
    ("500 ₽ или 500 ₽", "500 ₽ или 500 ₽"),
    ("500 ₽, предоплата 100 ₽", "500 ₽, предоплата 100 ₽"),
    ("500 ₽, детям бесплатно", "500 ₽, детям бесплатно"),
    ("бесплатно", "бесплатно"),
    ("0 ₽ или 1000 ₽", "0 ₽ или 1000 ₽"),
    ("1000–2000 ₽", "1000–2000 ₽"),
]


@pytest.mark.parametrize("price,expected", CASES)
def test_static_price(price, expected):
    assert preview_price(price) == expected
    event = {"price": price, "date": "2027-01-07", "artist": "Концерт"}
    assert f">{expected}</span>" in render_card(event)
    assert event["price"] == price


def test_full_price_remains_in_schema_and_detail_page(project_root):
    assert FESTIVAL in make_jsonld_events([{"price": FESTIVAL, "date": "2027-01-07"}])
    assert preview_price_js() not in (project_root / "event.html").read_text()


@pytest.mark.parametrize("template,free", [("index.html", "Вход свободный"), ("genre.html", "Бесплатно")])
def test_dynamic_price(project_root, template, free):
    js = preview_price_js(free)
    assert js in (project_root / template).read_text()
    if not shutil.which("node"):
        pytest.skip("Node.js не установлен")
    values = [price for price, _ in CASES] + [None]
    result = subprocess.run(
        ["node", "-e", js + f"\nconsole.log(JSON.stringify({json.dumps(values)}.map(priceText)))"],
        check=True, capture_output=True, text=True, timeout=10,
    )
    assert json.loads(result.stdout) == [
        free if price == "бесплатно" else expected for price, expected in CASES
    ] + ["Цена не указана"]
