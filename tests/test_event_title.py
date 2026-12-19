"""An edited program title must not change performer identity or artist links."""
import json
from pathlib import Path

from bs4 import BeautifulSoup

from generate_pages import (
    event_meta, make_artist_jsonld, make_current_events_page,
    make_event_page, make_jsonld_events, make_venue_jsonld, render_card,
    resolve_artist_slugs,
)


def graph(source):
    soup = BeautifulSoup(source, 'html.parser')
    return json.loads(soup.find('script', type='application/ld+json').string)['@graph']


def test_edited_title_is_displayed_while_performer_identity_is_preserved():
    event = {'id': '12345678', 'title': 'Зимний джаз <вечер>', 'artist': 'Квартет',
             'date': '2999-01-05', 'venue': 'Клуб', 'source_city': 'Севастополь'}
    resolve_artist_slugs([event], {'Квартет': 'quartet'})
    assert event['artist_slugs'] == ['quartet']
    assert event['artist'] == 'Квартет'
    assert event_meta(event)[0].startswith(event['title'])
    card = BeautifulSoup(render_card(event), 'html.parser')
    assert event['title'] in card.get_text()
    assert not card.find('вечер')
    current = BeautifulSoup(make_current_events_page([event], '2999-01-01', ''), 'html.parser')
    assert current.find('a', string=event['title'])['href'].endswith('/event/12345678')
    schemas = [make_jsonld_events([event]),
               make_venue_jsonld({'name':'Клуб', 'city':'Севастополь'}, [event], '2999-01-01'),
               make_artist_jsonld({'name':'Квартет'}, [event], '2999-01-01')]
    for schema in schemas:
        item = next(item for item in graph(schema) if item['@type'] == 'MusicEvent')
        assert item['name'] == event['title']
        assert item['performer']['name'] == event['artist']
    page = BeautifulSoup(make_event_page(event, [event], '2999-01-01'), 'html.parser')
    assert page.title.string.startswith(event['title'])


def test_legacy_event_uses_artist_as_title():
    event = {'id':'12345678', 'artist':'Квартет', 'date':'2999-01-05'}
    assert graph(make_jsonld_events([event]))[0]['name'] == 'Квартет'
    assert event_meta(event)[0].startswith('Квартет')
