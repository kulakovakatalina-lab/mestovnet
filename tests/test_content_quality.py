import json
from PIL import Image
from scripts.content_quality import audit


def data(tmp_path, events, *, artists=None, venue_description='Описание'):
    image = tmp_path / 'images/events/test.png'
    image.parent.mkdir(parents=True)
    Image.new('RGB', (8, 8), 'red').save(image)
    payload = {
        'events.json': events,
        'venues.json': [dict(slug='hall', name='Зал', aliases=['Зал'], city='Севастополь',
                             description=venue_description, event_count=999, desc_baseline_count=1)],
        'artists.json': artists or [],
        'cities.json': [dict(name='Севастополь', aliases=[]), dict(name='Симферополь', aliases=[])],
    }
    for name, value in payload.items():
        (tmp_path / name).write_text(json.dumps(value, ensure_ascii=False))
    return tmp_path


def event(ident='one', **values):
    return dict(id=ident, date='2026-12-20', artist='Квартет', venue='Зал',
                source_city='Севастополь', description='Программа', image='/images/events/test.png',
                source_url='https://t.me/official/' + ident, **values)


def test_audit_has_no_staleness_only_findings(tmp_path):
    report = audit(data(tmp_path, [event()]), today='2026-12-14')
    assert report['checked_events'] == 1
    assert report['findings'] == []


def test_reports_concrete_title_city_image_and_description_problems_with_source(tmp_path):
    row = event();row.update(artist='Дуэт (скрипка', source_city='Симферополь',
                            description='', image='/images/events/missing.png')
    report = audit(data(tmp_path, [row], venue_description=''), today='2026-12-14')
    assert {'unbalanced_title','city_venue_conflict','broken_image','empty_event_description',
            'empty_venue_description'} <= report['counts'].keys()
    assert all(f['event_id'] == row['id'] and f['source_url'] == row['source_url'] for f in report['findings'])


def test_different_programmes_sharing_image_are_reviewed_but_tour_variants_are_not(tmp_path):
    first, second = event('one'), event('two');second['artist']='Другой квартет'
    root = data(tmp_path, [first, second])
    report = audit(root, today='2026-12-14')
    assert report['counts']['shared_image_different_programmes'] == 2
    first['artist']='Аура шоу. Новогодняя сказка'
    second['artist']='Аура Шоу. Новогодняя сказка. Оркестр при свечах'
    (root / 'events.json').write_text(json.dumps([first,second]))
    report = audit(root, today='2026-12-14')
    assert not report['findings']
    assert report['shared_images'][0]['different_programmes'] is False


def test_invalid_current_date_does_not_crash_audit_and_past_is_skipped(tmp_path):
    invalid, past = event(), event('past');invalid.update(date='2026-12-XX',needs_review=True)
    past['date']='2026-12-01'
    report = audit(data(tmp_path,[invalid,past]), today='2026-12-14')
    assert report['checked_events'] == 1
    assert report['counts']['invalid_date'] == 1
    assert report['findings'][0]['published'] is False


def test_audit_reports_both_ids_of_future_duplicate_only(tmp_path):
    one, two, later = [event(key, time=at) for key, at in
                       [('one', '17:00'), ('two', '17:00'), ('later', '19:00')]]
    for item in (one, later):
        item['venue'] = 'Центр культуры и искусства'
    two['venue'] = 'Севастопольский ЦКиИ'
    past = [dict(e, id='old-' + e['id'], date='2026-12-10') for e in (one, two)]
    root = data(tmp_path, [one, two, later, *past, dict(one, id='cancelled', cancelled=True)])
    findings = audit(root, today='2026-12-14')['findings']
    duplicates = [f for f in findings if f['code'] == 'possible_duplicate']
    assert [f['event_id'] for f in duplicates] == ['one', 'two']
    assert all(f['related_event_ids'] == ['one', 'two'] for f in duplicates)
