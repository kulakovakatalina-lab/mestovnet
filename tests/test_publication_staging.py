"""Exercise the real Git index in disposable repositories without remote access."""
from pathlib import Path
import subprocess
import pytest
from scripts.stage_publication import stage_publication


def git(root,*args):
    return subprocess.check_output(['git',*args],cwd=root,text=True).strip()


def baseline(tmp_path, legacy=False):
    git(tmp_path,'init','-q')
    (tmp_path/'events.json').write_text('[]\n')
    if legacy:(tmp_path/'.legacy-generated-pages-migrated.json').write_text('{}\n')
    git(tmp_path,'add','--','events.json',*(['.legacy-generated-pages-migrated.json'] if legacy else []))
    git(tmp_path,'-c','user.name=Test fixture','-c','user.email=fixture@example.test','commit','-qm','Baseline fixture')
    return tmp_path


def test_absent_optional_paths_do_not_block_modified_events_or_add_secrets(tmp_path):
    root=baseline(tmp_path)
    (root/'events.json').write_text('[{"id":"12345678"}]\n')
    (root/'.env').write_text('PRIVATE=fixture\n')
    (root/'testscratch').write_text('unrelated\n')
    (root/'event').mkdir();(root/'event'/'12345678').write_text('generated page')
    (root/'event'/'.env').write_text('PRIVATE=fixture\n')
    assert set(stage_publication(root))=={'events.json','event/12345678'}
    assert not (root/'settings.json').exists()
    assert not (root/'.legacy-generated-pages-migrated.json').exists()
    assert git(root,'diff','--cached','--name-only').splitlines()==['event/12345678','events.json']


def test_deleted_tracked_marker_and_removed_directory_are_staged(tmp_path):
    root=baseline(tmp_path,legacy=True)
    (root/'event').mkdir();page=root/'event'/'12345678';page.write_text('old')
    git(root,'add','--','event/12345678')
    git(root,'-c','user.name=Test fixture','-c','user.email=fixture@example.test','commit','-qm','Generated page fixture')
    (root/'.legacy-generated-pages-migrated.json').unlink();page.unlink();page.parent.rmdir()
    assert set(stage_publication(root))=={'.legacy-generated-pages-migrated.json','event/12345678'}
    assert git(root,'diff','--cached','--diff-filter=D','--name-only').splitlines()==['.legacy-generated-pages-migrated.json','event/12345678']


def test_no_changes_and_no_generated_paths_leaves_empty_index(tmp_path):
    root=baseline(tmp_path)
    (root/'testscratch').write_text('unrelated')
    assert stage_publication(root)==[]
    assert stage_publication(root)==[]


def test_existing_out_of_scope_staging_fails_closed(tmp_path):
    root=baseline(tmp_path)
    (root/'.env').write_text('PRIVATE=fixture')
    git(root,'add','--','.env')
    with pytest.raises(ValueError,match='outside publication allowlist'):
        stage_publication(root)
