"""Offline moderation contract. No Telegram, GitHub or production KV access."""
from datetime import datetime
import json
from pathlib import Path
import shutil
import subprocess
from zoneinfo import ZoneInfo

import pytest

import moderation_queue as moderation

NOW = datetime(2026, 12, 14, 14, 0, tzinfo=ZoneInfo("Europe/Moscow"))


def cards():
    return [dict(id=key, artist=name, venue="Клуб", source_city="Севастополь",
                 date="2999-12-15", time="18:00", price="500 ₽", image="/poster.jpg",
                 description=name + " играет джаз", source_url=f"https://example.test/{key}")
            for key, name in [("11111111", "Первый"), ("22222222", "Второй")]]


def test_only_mutual_schedule_conflicts_become_one_task(tmp_path, monkeypatch):
    entries = cards()
    for key in ("33333333", "44444444"):
        entries.append(dict(entries[0], id=key, artist="Группа " + key, description=key, time="20:00" if key.startswith("3") else "21:00",
                            source_conflicts=[{"field": "time", "values": {"20:00": ["link"]}}]))
    for key in ("EVENTS", "QUEUE", "DECISIONS_CACHE"):
        monkeypatch.setattr(moderation, key, tmp_path / key)
    moderation.EVENTS.write_text(json.dumps(entries))
    decisions = []
    monkeypatch.setattr(moderation, "load_decisions", lambda: decisions)

    def sync():
        moderation.main()
        return json.loads(moderation.QUEUE.read_text())

    first, second, *singles = sync()
    assert first["group_id"] == second["group_id"]
    assert len(singles) == 2 and all("group_id" not in e for e in singles)
    assert first["conflict_cards"][0]["source_url"] == second["source_url"]
    decisions.append(dict(event_id=first["id"], status="approved", reasons=first["reasons"],
                          fingerprint=first["fingerprint"], decided_at="2026-12-14T14:00:00Z"))
    remaining = sync()
    assert [e["id"] for e in remaining] == [e["id"] for e in [second, *singles]]
    assert remaining[0]["conflict_cards"][0]["id"] == first["id"]
    assert sync() == remaining

    # A decision read for the first time after the card changed must not be
    # rebound to the new content simply because its reasons are unchanged.
    moderation.DECISIONS_CACHE.unlink()
    entries[0]["price"] = "900 ₽"
    moderation.EVENTS.write_text(json.dumps(entries))
    reopened = sync()
    assert reopened[0]["fingerprint"] != first["fingerprint"]
    assert reopened[1]["revision"] != second["revision"]


def test_72_hours_are_measured_from_moscow_time():
    events = [dict(e, date="2026-12-17", time=clock)
              for e, clock in zip(cards(), ["14:01", "14:00"])]
    moderation.prepare_tasks(events, events, {}, NOW)
    assert [(e["time"], e["priority"]) for e in events] == [("14:00", 0), ("14:01", 1)]


def test_worker_groups_actions_and_refuses_stale_clicks(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for the Worker")
    events = cards()
    for e in events:
        e.update(reasons=["Конфликт"], fingerprint=moderation.event_fingerprint(e, ["Конфликт"]))
    moderation.prepare_tasks(events, events, moderation.schedule_conflicts(events), NOW)
    worker = (Path(__file__).resolve().parents[1] / "bot-cloudflare" / "worker.js").read_text()
    script = worker + "\nconst queue = " + json.dumps(events) + ";\n" + r"""
import assert from 'node:assert/strict';
const calls = [], writes = [], store = new Map();
const env = { ADMIN_ID: "44", GITHUB_MODERATION_TOKEN: "test", KV: {
  get: async key => store.get(key), put: async (k, value) => {
    writes.push(k); store.set(k, JSON.parse(value));
  },
}};
store.set("moderation:11111111", { status: "approved", fingerprint: "old-version" });
globalThis.fetch = async (url, opts) => {
  if (url === MODERATION_URL) return Response.json(queue);
  calls.push([url.split("/").pop(), JSON.parse(opts.body)]);
  return Response.json({ok:true});
};
const click = (data, id=44) => onCallback(env, {
  data, id:"callback", from:{id}, message:{message_id:123, chat:{id:99}},
});
await click("mod:start");
const text = calls.map(([, p]) => p.text).join(" ");
for (const item of queue) {
  assert.ok(text.includes(item.artist) && text.includes(item.source_url) && text.includes(item.description));
}
const keyboards = calls.filter(([,p]) => p.reply_markup);
assert.equal(keyboards.length, 1);
const [a,b] = keyboards[0][1].reply_markup.inline_keyboard;
assert.ok(a[0].callback_data.length <= 64 && b[1].callback_data.length <= 64);
await click(a[0].callback_data, 45);
await click("mod:a:11111111:1");
await click(a[0].callback_data.replace(/:[a-f0-9]{16}$/, ":1234567890123456"));
assert.deepEqual(writes, []);
await click(a[0].callback_data);
await click(a[1].callback_data);
assert.deepEqual(writes, ["moderation:11111111"]);
assert.equal(store.get(writes[0]).fingerprint, queue[0].fingerprint);
assert.equal(store.get(writes[0]).status, "approved");
assert.ok(calls.some(([method, p]) => method==="editMessageReplyMarkup" &&
  p.reply_markup.inline_keyboard[0][1].callback_data === b[1].callback_data));
await click(b[1].callback_data);
assert.deepEqual(writes, ["moderation:11111111","moderation:22222222"]);
assert.equal(store.get(writes[1]).status, "rejected");
assert.equal(calls.filter(([method]) => method==="dispatches").length, 2);
"""
    path = tmp_path / "test.mjs"
    path.write_text(script)
    subprocess.run([node, str(path)], check=True)
