"""Stage only publication outputs, including tracked deletions and optional files."""
import argparse
from pathlib import Path
import os
import subprocess

FILES = frozenset({
    'events.json', 'event_edits.json', 'moderation.json', 'moderation_decisions.json',
    'source_health.json', 'artists.json', 'venues.json', 'settings.json',
    '.generated-pages.json', '.legacy-generated-pages-migrated.json',
    'index.html', 'sitemap.xml', 'robots.txt',
})
DIRECTORIES = ('cities/', 'genre/', 'venues/', 'artist/', 'event/', 'current-events/', 'images/events/')


def allowed(path):
    # Optional generated directories must never admit dotenv credentials.
    if any(part == '.env' or part.startswith('.env.') for part in path.split('/')):
        return False
    return path in FILES or path.startswith(DIRECTORIES)


def stage_publication(root='.'):
    root = Path(root)
    def git_paths(*args):
        output = subprocess.check_output(['git', '--literal-pathspecs', *args], cwd=root)
        return [os.fsdecode(path) for path in output.split(b'\0') if path]
    staged = git_paths('diff', '--cached', '--name-only', '-z')
    if any(not allowed(path) for path in staged):
        raise ValueError('Index contains files outside publication allowlist')
    # ls-files tolerates never-created optional paths, unlike git add. Deleted
    # tracked files remain discoverable here and are explicitly staged below.
    candidates = git_paths('ls-files', '--modified', '--deleted', '--others',
                           '--exclude-standard', '-z', '--', *sorted(FILES), *DIRECTORIES)
    paths = sorted({path for path in candidates if allowed(path)})
    for start in range(0, len(paths), 128):
        subprocess.run(['git', '--literal-pathspecs', 'add', '-A', '--', *paths[start:start+128]],
                       cwd=root, check=True)
    return git_paths('diff', '--cached', '--name-only', '-z')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default='.')
    args = parser.parse_args()
    print(f'Staged {len(stage_publication(args.root))} publication files')
