"""Exercise snapshot tags and normal atomic pushes against a real local remote."""
import json
from pathlib import Path
import subprocess

import pytest
from scripts import version_snapshot as versions


def run(cwd, *args):
    return subprocess.check_output(['git', *args], cwd=cwd, text=True).strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    remote, checkout = tmp_path / 'remote.git', tmp_path / 'checkout'
    run(tmp_path, 'init', '--bare', str(remote))
    checkout.mkdir()
    run(checkout, 'init', '--initial-branch=main')
    run(checkout, 'config', 'user.name', 'Snapshot test')
    run(checkout, 'config', 'user.email', 'snapshot@example.invalid')
    run(checkout, 'remote', 'add', 'origin', str(remote))
    monkeypatch.chdir(checkout)
    return checkout, remote


def commit(repo, text):
    (repo / 'data.json').write_text(text)
    run(repo, 'add', 'data.json')
    run(repo, 'commit', '-m', text)
    return run(repo, 'rev-parse', 'HEAD')


def test_protects_main_and_published_then_tags_new_parser_commit(repo, monkeypatch):
    checkout, remote = repo
    published = commit(checkout, 'old publication')
    initial = commit(checkout, 'current main')
    run(checkout, 'push', '-u', 'origin', 'main')
    monkeypatch.setattr(versions, 'live_revision', lambda: published)
    before = checkout / 'before.json'
    versions.protect(before)
    state = json.loads(before.read_text())
    assert state['before_revision'] == initial
    assert set(state['tags']) == {published, initial}
    tags_before = run(checkout, 'ls-remote', '--tags', 'origin')
    for sha, tag in state['tags'].items():
        assert run(checkout, 'rev-parse', tag + '^{commit}') == sha
        assert f'refs/tags/{tag}^{{}}' in tags_before
    versions.protect(before)
    assert run(checkout, 'ls-remote', '--tags', 'origin') == tags_before
    new = commit(checkout, 'parser result')
    output = checkout / 'after.json'
    versions.publish(before, output)
    assert run(checkout, 'ls-remote', 'origin', 'refs/heads/main').split()[0] == new
    saved = json.loads(output.read_text())
    assert saved['revision'] == new
    tag = saved['tags'][new]
    assert run(checkout, 'rev-parse', tag + '^{commit}') == new
    assert f'refs/tags/{tag}^{{}}' in run(checkout, 'ls-remote', '--tags', 'origin')


def test_parallel_main_change_stops_publication_without_moving_tags(repo, monkeypatch):
    checkout, remote = repo
    initial = commit(checkout, 'initial')
    run(checkout, 'push', '-u', 'origin', 'main')
    monkeypatch.setattr(versions, 'live_revision', lambda: initial)
    before = checkout / 'before.json'
    versions.protect(before)
    tags = run(checkout, 'ls-remote', '--tags', 'origin')
    parallel = commit(checkout, 'parallel update')
    run(checkout, 'push', 'origin', 'main')
    with pytest.raises(ValueError, match='main changed'):
        versions.publish(before, checkout / 'after.json')
    assert not (checkout / 'after.json').exists()
    assert run(checkout, 'ls-remote', 'origin', 'refs/heads/main').split()[0] == parallel
    assert run(checkout, 'ls-remote', '--tags', 'origin') == tags


def test_unexpected_deployment_change_stops_parser_publication(repo, monkeypatch):
    checkout, remote = repo
    initial = commit(checkout, 'initial')
    run(checkout, 'push', '-u', 'origin', 'main')
    monkeypatch.setattr(versions, 'live_revision', lambda: initial)
    before = checkout / 'before.json'
    versions.protect(before)
    tags = run(checkout, 'ls-remote', '--tags', 'origin')
    commit(checkout, 'parser result')
    monkeypatch.setattr(versions, 'live_revision', lambda: 'a' * 40)
    with pytest.raises(ValueError, match='Published version changed'):
        versions.publish(before, checkout / 'after.json')
    assert run(checkout, 'ls-remote', 'origin', 'refs/heads/main').split()[0] == initial
    assert run(checkout, 'ls-remote', '--tags', 'origin') == tags
