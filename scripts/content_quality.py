"""Read-only audit of current event cards. Findings are evidence for editorial review."""
import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
from generate_pages import (build_artist_alias_lookup, build_venue_alias_lookup,
                            resolve_artist_slugs, resolve_venue_slugs)
from moderation_queue import is_placeholder_title
from parser import _events_are_duplicates, _normalize, _valid_date_or_none, moscow_today


def balanced(title):
    stack = []
    closing = {')': '(', ']': '[', '»': '«'}
    for char in title:
        if char in closing.values():
            stack.append(char)
        elif char in closing:
            if not stack or stack.pop() != closing[char]:
                return False
    return not stack


def audit(root, *, today=None, days=None, check_site=False):
    root = Path(root).resolve()
    today = today or moscow_today()
    until = (date.fromisoformat(today) + timedelta(days=days)).isoformat() if days else None
    def read(name):
        return json.loads((root / name).read_text(encoding='utf-8'))
    events = []
    for raw in read('events.json'):
        if raw.get('moderation_status') == 'rejected' or raw.get('source_status') == 'cancelled' or raw.get('cancelled'):
            continue
        day = _valid_date_or_none(raw.get('date'))
        if day is None:
            if raw.get('moderation_status') != 'archived':
                events.append(dict(raw))
        elif day >= today and (not until or day < until):
            events.append(dict(raw))
    venues, artists = read('venues.json'), read('artists.json')
    resolve_venue_slugs(events, build_venue_alias_lookup(venues))
    resolve_artist_slugs(events, build_artist_alias_lookup(artists))
    venue_by_slug = {v['slug']: v for v in venues}
    artist_by_slug = {a['slug']: a for a in artists}
    city_aliases = {}
    for city in read('cities.json'):
        for label in [city['name'], *city.get('aliases', [])]:
            city_aliases[_normalize(label)] = city['name']
    def city(label):
        return city_aliases.get(_normalize(label or ''), label or '')
    findings, image_groups, images = [], defaultdict(list), {}
    def add(event, code, detail, **extra):
        day = _valid_date_or_none(event.get('date'))
        age = (date.fromisoformat(day) - date.fromisoformat(today)).days if day else 99999
        findings.append(dict(event_id=event['id'], date=event.get('date') or '', title=event.get('artist'),
                             venue=event.get('venue'), source_url=event.get('source_url'),
                             additional_sources=event.get('additional_sources') or [],
                             event_url='https://mestov.net/event/' + event['id'],
                             published=not event.get('needs_review'), priority=0 if age <= 3 else 1 if age < 14 else 2,
                             code=code, detail=detail, **extra))
    by_date = defaultdict(list)
    for e in events:
        if not _valid_date_or_none(e.get('date')):
            add(e, 'invalid_date', 'Нет корректной календарной даты')
        elif e.get('moderation_status') != 'archived':
            by_date[e['date']].append(e)
        title = e.get('artist') or ''
        if is_placeholder_title(title) or _normalize(title) in {'новогодний концерт', 'концерт'}:
            add(e, 'generic_title', 'Заголовок не называет исполнителя или конкретную программу')
        if not balanced(title):
            add(e, 'unbalanced_title', 'В заголовке не согласованы скобки или кавычки')
        if not (e.get('description') or '').strip():
            add(e, 'empty_event_description', 'Пустое описание мероприятия')
        v = venue_by_slug.get(e.get('venue_slug'))
        if not v:
            add(e, 'unlinked_venue', 'Площадка не связана со справочником')
        else:
            if city(v.get('city')) != city(e.get('source_city')):
                add(e, 'city_venue_conflict', f"В событии: {e.get('source_city')}; в площадке: {v.get('city')}", entity_slug=v['slug'])
            if _normalize(v['name']) in city_aliases:
                add(e, 'city_instead_of_venue', 'Вместо площадки указана карточка города', entity_slug=v['slug'])
            if not (v.get('description') or '').strip():
                add(e, 'empty_venue_description', 'Пустое описание площадки', entity_slug=v['slug'])
        for slug in e.get('artist_slugs') or []:
            if not (artist_by_slug[slug].get('description') or '').strip():
                add(e, 'empty_artist_description', 'Пустое описание исполнителя', entity_slug=slug)
        if e.get('editorial_review'):
            add(e, 'editorial_review', e['editorial_review'])
        image = e.get('image')
        if not image:
            add(e, 'missing_image', 'Изображение отсутствует')
            continue
        if not image.startswith('/images/events/'):
            add(e, 'unverified_image_path', 'Изображение вне локального каталога афиш')
            continue
        if image not in images:
            try:
                path = (root / image.lstrip('/')).resolve()
                path.relative_to(root)
                with Image.open(path) as im:
                    im.load()
                    rgb = im.convert('RGB')
                    digest = hashlib.sha256(str(rgb.size).encode() + rgb.tobytes()).hexdigest()
                images[image] = {'digest': digest}
            except (OSError, ValueError, Image.DecompressionBombError) as error:
                images[image] = {'error': str(error)}
        if 'error' in images[image]:
            add(e, 'broken_image', images[image]['error'])
        else:
            image_groups[images[image]['digest']].append(e)
    for group in by_date.values():
        for i, first in enumerate(group):
            for other in group[i + 1:]:
                if first['id'] != other['id'] and _events_are_duplicates(first, other):
                    ids = sorted([first['id'], other['id']])
                    for item in (first, other):
                        add(item, 'possible_duplicate', 'Возможный дубль сеанса, проверьте источники',
                            related_event_ids=ids)
    shared = []
    for group in image_groups.values():
        if len(group) < 2:
            continue
        def compatible(a, b):
            if a.get('artist_slugs') and b.get('artist_slugs'):
                return set(a['artist_slugs']) == set(b['artist_slugs'])
            short, long = sorted([_normalize(a.get('artist') or ''), _normalize(b.get('artist') or '')], key=len)
            return short == long or (len(short.split()) >= 3 and long.startswith(short + ' '))
        different = any(not compatible(a, b) for i,a in enumerate(group) for b in group[i+1:])
        record = dict(event_ids=[e['id'] for e in group], image=group[0]['image'],
                      source_urls=[e.get('source_url') for e in group], different_programmes=different)
        shared.append(record)
        if different:
            for e in group:
                add(e, 'shared_image_different_programmes', 'Одно изображение у разных исполнителей или программ; требуется сверка оригинала',
                    related_event_ids=record['event_ids'])
    if check_site:
        def head(path):
            result = subprocess.run(['curl', '-fsSI', '--max-time', '20', 'https://mestov.net' + path], capture_output=True, text=True)
            if result.returncode or 'content-type: image/' not in result.stdout.lower():
                return path, 'Изображение недоступно на сайте или имеет неверный Content-Type'
            return path, None
        errors = dict(ThreadPoolExecutor(8).map(head, [p for p,v in images.items() if 'error' not in v]))
        for e in events:
            if errors.get(e.get('image')):
                add(e, 'image_unavailable_on_site', errors[e['image']])
    findings.sort(key=lambda f: (f['priority'], f['date'], f['code'], f['event_id']))
    return dict(data_sha256=hashlib.sha256((root / 'events.json').read_bytes()).hexdigest(), from_date=today, until_exclusive=until, checked_events=len(events), published_events=sum(not e.get('needs_review') for e in events), findings=findings,
                counts=dict(Counter(f['code'] for f in findings)), shared_images=shared,
                note='Повтор изображения — сигнал для сверки, не автоматическое доказательство ошибки. Срок пересмотра описаний не проверяется.')


def markdown(report):
    lines = [f"# Проверка актуальных карточек от {report['from_date']}", '',
             f"Проверено: {report['checked_events']}. Сигналов: {len(report['findings'])}.", '',
             '| ID | Дата | Проблема | Первоисточник |', '|---|---|---|---|']
    for row in report['findings']:
        detail = row['detail'].replace('|', '\\|').replace('\n', ' ')
        source = f"[Источник]({row['source_url']})" if row.get('source_url') else 'Нет ссылки'
        lines.append(f"| [{row['event_id']}]({row['event_url']}) | {row['date']} | {detail} | {source} |")
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    cli.add_argument('--days', type=int)
    cli.add_argument('--check-site', action='store_true')
    cli.add_argument('--output', type=Path, required=True)
    cli.add_argument('--markdown', type=Path)
    args = cli.parse_args()
    report = audit(args.root, days=args.days, check_site=args.check_site)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(markdown(report))
    print(json.dumps({'checked_events': report['checked_events'], 'findings': report['counts']}, ensure_ascii=False))
