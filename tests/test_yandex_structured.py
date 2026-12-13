import json
from fetch_yandex_afisha import parse_apollo_listing


def test_only_single_session_in_requested_city_with_explicit_year():
    event = {"title": "Оркестр", "url": "/sevastopol/concert/orchestra",
             "type": {"code": "concert"}}
    schedule = {"onlyPlace": {"__ref": "p"}, "dates": ["2027-01-04"],
                "regularity": {"singleShowtime": "2027-01-04T17:00:00"},
                "prices": [{"currency": "rub", "value": 50000}]}
    state = {"ROOT_QUERY": {"actualEventsById:1": [
        {"event": {"__ref": "e"}, "scheduleInfo": schedule},
        {"event": {"__ref": "e"}, "scheduleInfo": {**schedule, "onlyPlace": None}},
    ]}, "e": event, "p": {"title": "Зал"}}
    html = "<script>window['__APOLLO_STATE__'] = " + json.dumps(state) + ";</script>"
    posts = parse_apollo_listing(html, "sevastopol", "Севастополь")
    assert len(posts) == 1
    assert posts[0]["_prefilled"]["date"] == "2027-01-04"
    assert posts[0]["_prefilled"]["time"] == "17:00"
    assert posts[0]["_prefilled"]["price"] == "от 500 ₽"
    assert parse_apollo_listing(html, "yalta", "Ялта") == []
    assert parse_apollo_listing("<p>legacy</p>", "yalta", "Ялта") is None
