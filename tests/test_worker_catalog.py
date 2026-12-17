"""Exercise the real Worker HTTP handler without production KV or Telegram."""
from pathlib import Path
import shutil
import subprocess
import pytest


def test_catalog_never_returns_unpublished_cards_even_with_archive(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for Worker contract")
    worker = (Path(__file__).resolve().parents[1] / "bot-cloudflare" / "worker.js").read_text()
    script = worker.replace("export default {", "const worker = {") + r"""
import assert from 'node:assert/strict';
const base = {date:'2999-12-26', time:'16:00', artist:'Программа', source_city:'Севастополь'};
const events = [
  {...base,id:'review',needs_review:true},
  {...base,id:'rejected',moderation_status:'rejected'},
  {...base,id:'cancelled',cancelled:true},
  {...base,id:'source-cancelled',source_status:'cancelled'},
  {...base,id:'approved',moderation_status:'approved'},
  {...base,id:'legacy'},
  {...base,id:'past',date:'2000-01-01'},
  {...base,id:'past-rejected',date:'2000-01-01',moderation_status:'rejected'},
];
const env = {KV:{get:async () => ({events})}};
async function read(query) {
  const response = await worker.fetch(new Request('https://worker.test/api/events'+query),env,{});
  assert.equal(response.status,200);
  return (await response.json()).map(e=>e.id);
}
assert.deepEqual(await read(''),['approved','legacy']);
assert.deepEqual(await read('?limit=1'),['approved']);
assert.deepEqual(await read('?include=past'),['past','approved','legacy']);
"""
    path = tmp_path / "catalog.mjs"
    path.write_text(script)
    subprocess.run([node, str(path)], check=True)
