"""Protect published/parser revisions with immutable content tags before every run."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
from zoneinfo import ZoneInfo


def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()


def live_revision():
    curl = ['curl', '--fail', '--silent', '--show-error', '--max-time', '30']
    try:
        marker = subprocess.check_output(
            [*curl, 'https://mestov.net/deployment.json'], text=True,
        )
    except subprocess.CalledProcessError as error:
        # A CDN connection failure can leave the published marker available at origin.
        if error.returncode not in {5, 6, 7, 18, 28, 52, 55, 56}:
            raise
        print('Сайт не ответил на запрос версии, проверяем маркер в Object Storage.')
        marker = subprocess.check_output(
            [*curl, 'https://storage.yandexcloud.net/mestov.net/deployment.json'],
            text=True,
        )
    data = json.loads(marker)
    revision = data.get('revision', '')
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Invalid deployment revision')
    git('merge-base', '--is-ancestor', revision, 'origin/main')
    return revision


def version_tags(revisions):
    day = datetime.now(ZoneInfo('Europe/Moscow')).strftime('%Y%m%d')
    existing = {}
    used = []
    for row in git('for-each-ref', '--format=%(refname:short) %(objectname) %(*objectname)', 'refs/tags/content-*').splitlines():
        parts = row.split()
        if not re.fullmatch(r'content-\d{8}-\d+', parts[0]):
            continue
        existing[parts[0]] = parts[2] if len(parts) == 3 else parts[1]
        if parts[0].startswith(f'content-{day}-'):
            used.append(int(parts[0].rsplit('-', 1)[1]))
    number = max(used, default=-1) + 1
    selected, created = {}, []
    for revision in dict.fromkeys(revisions):
        tag = next((name for name, sha in existing.items() if sha == revision), None)
        if tag is None:
            tag = f'content-{day}-{number:02}'
            number += 1
            git('tag', '-a', tag, revision, '-m', f'Parser snapshot {revision}')
            existing[tag] = revision
            created.append(tag)
        selected[revision] = tag
    return selected, created


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(data, ensure_ascii=False))


def protect(output):
    git('fetch', 'origin', 'main', '--tags')
    head = git('rev-parse', 'HEAD')
    if head != git('rev-parse', 'origin/main'):
        raise ValueError('main changed before parser start; restart from fresh main')
    published = live_revision()
    tags, created = version_tags([head, published])
    if created:
        git('push', '--atomic', 'origin', *['refs/tags/' + tag for tag in created])
    save(output, {'before_revision': head, 'published_revision': published, 'tags': tags})


def publish(before_file, output):
    before = json.loads(before_file.read_text())
    git('fetch', 'origin', 'main', '--tags')
    base, head = before['before_revision'], git('rev-parse', 'HEAD')
    if git('rev-parse', 'origin/main') != base or git('rev-parse', 'HEAD^') != base:
        raise ValueError('main changed during parsing; do not overwrite parallel changes')
    if live_revision() not in {base, before['published_revision']}:
        raise ValueError('Published version changed unexpectedly during parsing')
    tags, created = version_tags([head])
    git('push', '--atomic', 'origin', 'HEAD:main',
        *['refs/tags/' + tag for tag in created])
    save(output, {'revision': head, 'tags': tags, 'before': before})


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('mode', choices=['protect', 'publish'])
    cli.add_argument('--output', type=Path, required=True)
    cli.add_argument('--before', type=Path)
    args = cli.parse_args()
    if args.mode == 'protect':
        protect(args.output)
    elif args.before is None:
        cli.error('--before is required for publish')
    else:
        publish(args.before, args.output)
