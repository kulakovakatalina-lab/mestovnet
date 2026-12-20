import json
from pathlib import Path
import shutil
import subprocess
import sys

from generate_pages import VENUE_PAGE_REDIRECTS, build_venue_alias_lookup, make_venue_redirect_page

ROOT=Path(__file__).resolve().parents[1]
CANON='dzhaz-klub-irey-simferopol'
OLD='simferopol-dzhaz-klub-irey'
OLD_NAME='Симферополь, джаз-клуб «Ирей»'


def test_irey_alias_and_old_url_resolve_to_existing_canonical():
    venues=json.loads((ROOT/'venues.json').read_text())
    assert OLD not in {v['slug'] for v in venues}
    venue=next(v for v in venues if v['slug']==CANON)
    assert build_venue_alias_lookup(venues)[OLD_NAME]==CANON
    assert VENUE_PAGE_REDIRECTS[OLD]==CANON
    page=make_venue_redirect_page(venue)
    assert 'https://mestov.net/venues/'+CANON in page
    assert 'location.replace("/venues/'+CANON+'")' in page


def test_repeated_build_preserves_canonical_manual_fields_and_old_alias(tmp_path):
    from tests.test_build_scripts import _copy_for_build
    _copy_for_build(tmp_path)
    venues=json.loads((tmp_path/'venues.json').read_text())
    canon=next(v for v in venues if v['slug']==CANON)
    canon['lat'],canon['lon']=44.95,34.10
    expected={k:v for k,v in canon.items() if k not in ['event_count','aliases']}
    (tmp_path/'venues.json').write_text(json.dumps(venues,ensure_ascii=False))
    events=json.loads((tmp_path/'events.json').read_text())
    for e in events:
        if e['id']=='44109e81': e['venue']=OLD_NAME
    (tmp_path/'events.json').write_text(json.dumps(events,ensure_ascii=False))
    before=(tmp_path/'events.json').read_bytes()
    for _ in range(2):
        subprocess.run([sys.executable,'build_venues.py'],cwd=tmp_path,check=True,capture_output=True)
        built=json.loads((tmp_path/'venues.json').read_text())
        assert OLD not in {v['slug'] for v in built}
        actual=next(v for v in built if v['slug']==CANON)
        assert {k:v for k,v in actual.items() if k not in ['event_count','aliases']}==expected
        assert OLD_NAME in actual['aliases']
        assert (tmp_path/'events.json').read_bytes()==before
    for e in events:
        if e['id']=='44109e81': e['venue']=canon['name']
    (tmp_path/'events.json').write_text(json.dumps(events,ensure_ascii=False))
    subprocess.run([sys.executable,'build_venues.py'],cwd=tmp_path,check=True,capture_output=True)
    actual=next(v for v in json.loads((tmp_path/'venues.json').read_text()) if v['slug']==CANON)
    assert OLD_NAME in actual['aliases']  # Last historical spelling has disappeared.
