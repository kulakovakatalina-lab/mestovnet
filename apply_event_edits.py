"""Apply queued editor operations in a clean publication checkout, before moderation."""
import argparse
import json
from pathlib import Path
import re

from event_edits import apply_decisions, load_ledger, revision


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def run(root, decisions, results_path):
    root = Path(root)
    Path(results_path).parent.mkdir(parents=True, exist_ok=True)
    def read(name):
        return json.loads((root / name).read_text(encoding='utf-8'))
    before, ledger = read('events.json'), load_ledger(root / 'event_edits.json')
    after, edited_ledger, results = apply_decisions(before, decisions, ledger,
                                                  cities=read('cities.json'), venues=read('venues.json'))
    if after != before:
        write_json(root / 'events.json', after)
    if edited_ledger != ledger:
        write_json(root / 'event_edits.json', edited_ledger)
    write_json(Path(results_path), results)
    return results


def verified_results(results, events, deployment_revision, expected_revision):
    """Only a matching live release and event revision can produce 'published'."""
    by_id = {e['id']: e for e in events}
    verified = []
    for result in results:
        item = dict(result)
        if item['status'] == 'applied':
            event = by_id.get(item['event_id'])
            if (isinstance(deployment_revision, str) and re.fullmatch(r"[a-f0-9]{40}", deployment_revision)
                    and deployment_revision == expected_revision and event
                    and revision(event) == item['revision'] and not event.get('needs_review')
                    and event.get('moderation_status') != 'rejected' and not event.get('cancelled')
                    and event.get('source_status') != 'cancelled'):
                item.update(status='published', deployment_sha=deployment_revision)
            else:
                item.update(status='rejected', reason='Публикация этой версии карточки не подтверждена')
        verified.append(item)
    return verified


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument('--results', type=Path, required=True)
    parser.add_argument('--allow-offline', action='store_true', help='Use last synced decisions if Worker is unavailable')
    args = parser.parse_args()
    from moderation_queue import load_decisions, load_cached_decisions
    decisions = load_decisions()
    if decisions is None and args.allow_offline:
        decisions = load_cached_decisions()
    if decisions is None:
        raise SystemExit('Cannot read editor operations from Worker; no changes applied')
    results = run(args.root, decisions, args.results)
    print(f'Editor operations checked: {len(results)}')


if __name__ == '__main__':
    main()
