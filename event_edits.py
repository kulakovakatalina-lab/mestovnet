"""Versioned editorial changes. No network calls, credentials or side effects on import."""
from copy import deepcopy
from datetime import date
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
import uuid

ROOT = Path(__file__).resolve().parent
FIELDS = dict(artist=180, date=10, description=4000, price=160, source_city=100,
              source_url=2048, time=5, title=180, venue=250)
OPTIONAL = {'title', 'price'}
IDENTITY = ('date', 'time', 'artist', 'source_city', 'venue')
ID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{12})?')


def snapshot(event):
    return {key: event.get(key) for key in FIELDS}


def revision(event):
    raw = json.dumps(snapshot(event), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def validate(event, cities=None, venues=None):
    for key, limit in FIELDS.items():
        value = event.get(key)
        if value is None and key in OPTIONAL:
            continue
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f'{key}: требуется текст длиной до {limit} символов')
        checked_value = value.replace('\r\n', '\n') if key == 'description' else value
        if re.search(r'[\x00-\x09\x0b-\x1f\x7f\ud800-\udfff]', checked_value) or (key != 'description' and '\n' in value):
            raise ValueError(f'{key}: недопустимые символы')
    try:
        if date.fromisoformat(event['date']).isoformat() != event['date']:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError('date: нужен формат ГГГГ-ММ-ДД') from None
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', event['time']):
        raise ValueError('time: нужен формат ЧЧ:ММ')
    link = event.get('source_url')
    if link:
        parsed = urlsplit(link)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or re.search(r'[\s\\]', link):
            raise ValueError('source_url: нужна полная ссылка https без логина и пароля')
    if cities is not None and event['source_city'] not in {c['name'] for c in cities if c.get('slug') != 'all'}:
        raise ValueError('source_city: выберите населённый пункт из справочника')
    known = [v for v in venues or [] if event['venue'] in [v['name'], *v.get('aliases', [])]]
    if known and not any(v.get('city') == event['source_city'] for v in known):
        raise ValueError('venue: город не совпадает с проверенной площадкой')


def load_ledger(path=None):
    path = Path(path) if path is not None else ROOT / 'event_edits.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('operations'), list):
        raise ValueError('Неверный формат журнала ручных правок')
    return data


def apply_decisions(events, decisions, ledger, *, cities=None, venues=None):
    """Apply each operation once. Stale/invalid operations leave the event unchanged."""
    events, ledger = deepcopy(events), deepcopy(ledger)
    results = []
    recorded = {row['operation_id']: row for row in ledger['operations']}
    by_id = {row['id']: row for row in events}
    for decision in decisions:
        edit = decision.get('edit')
        if not edit:
            continue
        operation = edit.get('operation_id') if isinstance(edit, dict) else None
        result = dict(operation_id=operation, event_id=decision.get('event_id'), status='rejected')
        try:
            if not isinstance(edit, dict) or str(uuid.UUID(operation)) != operation or decision.get('status') != 'approved':
                raise ValueError('Неверная операция правки')
            event_id = decision.get('event_id')
            if not isinstance(event_id, str) or not ID.fullmatch(event_id):
                raise ValueError('Неверный ID события')
            if operation in recorded:
                prior = recorded[operation]
                if prior['event_id'] != event_id or prior['base_revision'] != edit.get('base_revision') or prior['changes'] != edit.get('changes'):
                    raise ValueError('ID операции уже использован для другой правки')
                results.append({**result, 'status':'applied', 'revision':prior['revision']})
                continue
            event = by_id.get(event_id)
            if not event or event.get('moderation_status') == 'rejected' or event.get('cancelled') or event.get('source_status') == 'cancelled':
                raise ValueError('Событие отсутствует, отклонено или отменено')
            if decision.get('source_url') != event.get('source_url'):
                raise ValueError('Источник карточки изменился')
            changes = deepcopy(edit.get('changes'))
            if not isinstance(changes, dict) or not changes or not set(changes) <= FIELDS.keys():
                raise ValueError('Неверный список полей')
            if edit.get('before') != snapshot(event) or edit.get('base_revision') != revision(event):
                raise ValueError('Версия карточки изменилась: откройте её заново')
            after = {**snapshot(event), **changes}
            validate(after, cities, venues)
            updated = {**event, **changes}
            from parser import _is_excluded_artist
            if _is_excluded_artist(updated):
                raise ValueError('Исполнитель исключён редакцией из публикации')
            updated['editorial_fields'] = list(dict.fromkeys([*event.get('editorial_fields', []), *changes]))
            # Publication approval is handled by moderation_queue against the edited fingerprint.
            updated.pop('editorial_review', None)
            updated.pop('description_summary', None)
            entry = dict(operation_id=operation, event_id=event_id, source_url=event.get('source_url'),
                         additional_sources=event.get('additional_sources', []), base_revision=revision(event),
                         before=snapshot(event), changes=changes, after=after, revision=revision(after),
                         decided_at=decision.get('decided_at', ''))
            ledger['operations'].append(deepcopy(entry))
            recorded[operation] = entry
            event.clear(); event.update(updated)
            results.append({**result, 'status':'applied', 'revision':entry['revision']})
        except (ValueError, TypeError, AttributeError) as error:
            result['reason'] = str(error)
            results.append(result)
    return events, ledger, results


def _url(value):
    return (value or '').rstrip('/').replace('https://vk.ru/', 'https://vk.com/')


def _identity(row):
    values = [row.get(key) for key in IDENTITY]
    if any(value is not None and not isinstance(value, str) for value in values):
        return None
    return tuple((value or '').strip().casefold().replace('ё', 'е') for value in values)


def apply_overrides(events, ledger=None, redirects=None):
    """Restore explicit edits before deduplication, including cleared fields and changed dates."""
    ledger = load_ledger() if ledger is None else ledger
    redirects = redirects or {}
    def canonical(key):
        seen = set()
        while key in redirects and key not in seen:
            seen.add(key); key = redirects[key]
        return key
    groups = {}
    for op in ledger['operations']:
        key = canonical(op['event_id'])
        group = groups.setdefault(key, dict(fields={}, identities=set(), urls=set()))
        group['fields'].update(op['changes'])
        group['identities'].update(value for value in [_identity(op['before']), _identity(op['after'])] if value is not None)
        group['urls'].update(_url(u) for u in [op['source_url'], op['after'].get('source_url'), *op.get('additional_sources', [])] if u)
    for event in events:
        explicit = canonical(event.get('id'))
        matches = [key for key, group in groups.items() if explicit == key or (
            _url(event.get('source_url')) in group['urls'] and _identity(event) in group['identities'])]
        if len(matches) != 1:
            continue
        key = matches[0]; fields = groups[key]['fields']
        event.update(deepcopy(fields)); event['id'] = key
        event['editorial_fields'] = list(dict.fromkeys([*event.get('editorial_fields', []), *fields]))
    return events


def publication_decision(decision, event, issues, fingerprint, ledger):
    """Only a successfully applied, exact edit can approve the edited version."""
    if not decision or not decision.get('edit'):
        return decision
    edit = decision['edit']
    operation = next((row for row in ledger['operations']
                      if isinstance(edit, dict) and row['operation_id'] == edit.get('operation_id')), None)
    valid = (decision.get('status') == 'approved' and operation
             and operation['event_id'] == event.get('id')
             and operation['source_url'] == decision.get('source_url')
             and operation['after'].get('source_url') == event.get('source_url')
             and operation['base_revision'] == edit.get('base_revision')
             and operation['before'] == edit.get('before')
             and operation['changes'] == edit.get('changes')
             and operation['revision'] == revision(event))
    if not valid:
        return {**decision, 'status':None}
    return {**decision, 'reasons':list(issues), 'fingerprint':fingerprint}
