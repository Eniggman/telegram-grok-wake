// v4.7.1: /pro is an owner task rewritten into a normal message (no event.command).
// Bare /pro stores a pending kv flag; the next message gets the prefix.
// Same in-memory SQLite + fake Bot API harness as burst.test.mjs.
import { register } from 'node:module';
import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';

register('./helpers/sdk-loader.mjs', import.meta.url);
const fake = await import('./helpers/fake-sdk.mjs');
const { handleMessage } = await import('../../serverless/tgcloud/lib/bridge.js');
const core = await import('../../serverless/tgcloud/lib/core.js');
const store = await import('../../serverless/tgcloud/lib/store.js');

const OWNER = 111;
const GUEST = 222;
const CFG = {
  owner_id: String(OWNER), allowed_ids: '', routine_url: 'https://routine.test/hook',
  routine_key: 'k'.repeat(20), placeholder: '🗨️ Думаю...', sticker_pack: 'TestPack',
};

beforeEach(() => {
  for (const t of ['kv', 'seen', 'messages', 'deliveries', 'album_parts', 'burst_parts', 'placeholders']) {
    fake.sqlite.exec(`DELETE FROM ${t}`);
  }
  for (const [k, v] of Object.entries(CFG)) fake.sqlite.prepare('INSERT INTO kv (k, v) VALUES (?, ?)').run(k, v);
  fake.calls.length = 0;
  fake.fetchCalls.length = 0;
});

let uid = 700;
const base = (id, who, over) => ({
  message_id: id, date: Math.floor(Date.now() / 1000) - 60,
  chat: { id: who, type: 'private' },
  from: { id: who, is_bot: false, first_name: who === OWNER ? 'A' : 'G' },
  ...over,
});
const text = (id, t, who = OWNER) => base(id, who, { text: t });
const send = async (m) => {
  const r = await handleMessage(m, { update: { update_id: ++uid } });
  if (r && (r.burst === 'queued' || r.album === 'queued')) return { ...r, ...(await fake.drainTasks()) }; // v5.1 tasks
  return r;
};
const count = (method) => fake.calls.filter((c) => c.method === method).length;
const historyCount = () => fake.sqlite.prepare('SELECT count(*) n FROM messages').get().n;
const pendingKey = (chat = OWNER, thread = 0) => store.pendingProKey(chat, thread);
const pendingRow = (chat = OWNER, thread = 0) =>
  fake.sqlite.prepare('SELECT v FROM kv WHERE k = ?').get(pendingKey(chat, thread));

test('/pro and /pro@MyBot without a task: prompt, pending kv, no delivery, no history', async () => {
  let id = 10;
  for (const raw of ['/pro', '/pro@MyBot', '/pro   ']) {
    fake.calls.length = 0;
    fake.fetchCalls.length = 0;
    const src = text(id++, raw);
    const original = src.text;
    const r = await send(src);
    assert.deepEqual(r, { command: '/pro', usage: true, pending: true });
    assert.equal(src.text, original);
    assert.equal(fake.fetchCalls.length, 0);
    assert.equal(count('sendSticker'), 0);
    assert.equal(count('sendMessage'), 1);
    assert.equal(fake.calls.find((c) => c.method === 'sendMessage').params.text, core.PRO_USAGE_TEXT);
    assert.equal(core.PRO_USAGE_TEXT, 'Какую задачу выполнить в режиме оркестратора? Напиши её следующим сообщением.');
    assert.equal(historyCount(), 0);
    const row = pendingRow();
    assert.ok(row && row.v);
    const ts = Number(row.v);
    assert.equal(Number.isFinite(ts), true);
    assert.ok(Math.abs(ts - Math.floor(Date.now() / 1000)) <= 5);
  }
});

test('after bare /pro, the next text is delivered with the orchestrator prefix and pending is cleared', async () => {
  const r0 = await send(text(20, '/pro'));
  assert.equal(r0.pending, true);
  assert.ok(pendingRow());
  fake.calls.length = 0;
  fake.fetchCalls.length = 0;
  const src = text(21, 'сделай скрипт бэкапа');
  const r = await send(src);
  assert.equal(r.delivered, true);
  assert.equal(src.text, 'сделай скрипт бэкапа');
  assert.equal(fake.fetchCalls.length, 1);
  const ev = fake.fetchCalls[0].body;
  assert.equal(ev.message.text, '[Режим оркестратора /pro] сделай скрипт бэкапа');
  assert.equal('command' in ev, false);
  assert.equal(count('sendSticker'), 1);
  const placeholder = fake.calls.find((c) => c.method === 'sendMessage');
  assert.equal(placeholder.params.text, '🗨️ Думаю...');
  const saved = fake.sqlite.prepare('SELECT role, text FROM messages WHERE tg_message_id = ?').get(21);
  assert.equal(saved.role, 'user');
  assert.equal(saved.text, '[Режим оркестратора /pro] сделай скрипт бэкапа');
  assert.equal(pendingRow(), undefined);
});

test('after bare /pro, a photo with caption is delivered with the prefix', async () => {
  await send(text(30, '/pro'));
  fake.calls.length = 0;
  fake.fetchCalls.length = 0;
  const src = base(31, OWNER, {
    caption: 'сделай бэкап',
    photo: [{ file_id: 'p1', file_size: 10, width: 2, height: 2 }],
  });
  const r = await send(src);
  assert.equal(r.delivered, true);
  assert.equal(fake.fetchCalls.length, 1);
  assert.equal(fake.fetchCalls[0].body.message.text, '[Режим оркестратора /pro] сделай бэкап');
  assert.equal('command' in fake.fetchCalls[0].body, false);
  assert.equal(pendingRow(), undefined);
});

test('/pro task is delivered as a normal message with the orchestrator prefix', async () => {
  const cases = [
    ['/pro сделай скрипт бэкапа', '[Режим оркестратора /pro] сделай скрипт бэкапа'],
    ['/Pro@MyBot сделай скрипт бэкапа', '[Режим оркестратора /pro] сделай скрипт бэкапа'],
  ];
  let id = 40;
  for (const [raw, expected] of cases) {
    fake.calls.length = 0;
    fake.fetchCalls.length = 0;
    const src = text(id, raw);
    const original = src.text;
    const r = await send(src);
    assert.equal(r.delivered, true);
    assert.equal(src.text, original);
    assert.equal(fake.fetchCalls.length, 1);
    const ev = fake.fetchCalls[0].body;
    assert.equal(ev.message.text, expected);
    assert.equal('command' in ev, false);
    assert.equal(count('sendSticker'), 1);
    const placeholder = fake.calls.find((c) => c.method === 'sendMessage');
    assert.equal(placeholder.params.text, '🗨️ Думаю...');
    const saved = fake.sqlite.prepare('SELECT role, text FROM messages WHERE tg_message_id = ?').get(id);
    assert.equal(saved.role, 'user');
    assert.equal(saved.text, expected);
    assert.equal(pendingRow(), undefined);
    id += 1;
  }
});

test('/pro <task> clears a previously pending flag', async () => {
  await send(text(50, '/pro'));
  assert.ok(pendingRow());
  fake.calls.length = 0;
  fake.fetchCalls.length = 0;
  const r = await send(text(51, '/pro сделай скрипт бэкапа'));
  assert.equal(r.delivered, true);
  assert.equal(fake.fetchCalls[0].body.message.text, '[Режим оркестратора /pro] сделай скрипт бэкапа');
  assert.equal(pendingRow(), undefined);
});

test('after bare /pro, a known command is handled normally and pending is cleared', async () => {
  await send(text(60, '/pro'));
  assert.ok(pendingRow());
  fake.calls.length = 0;
  fake.fetchCalls.length = 0;
  const r = await send(text(61, '/new'));
  assert.equal(r.command, '/new');
  assert.equal(fake.fetchCalls.length, 0);
  assert.equal(count('sendSticker'), 0);
  assert.equal(count('sendMessage'), 1);
  assert.match(fake.calls.find((c) => c.method === 'sendMessage').params.text, /История этого чата очищена/);
  assert.equal(pendingRow(), undefined);
});

test('bare /pro twice re-sets pending and prompts again', async () => {
  const a = await send(text(70, '/pro'));
  assert.equal(a.pending, true);
  const firstTs = pendingRow().v;
  fake.calls.length = 0;
  fake.fetchCalls.length = 0;
  const b = await send(text(71, '/pro'));
  assert.deepEqual(b, { command: '/pro', usage: true, pending: true });
  assert.equal(fake.fetchCalls.length, 0);
  assert.equal(count('sendMessage'), 1);
  assert.equal(fake.calls.find((c) => c.method === 'sendMessage').params.text, core.PRO_USAGE_TEXT);
  assert.ok(pendingRow());
  assert.equal(Number.isFinite(Number(pendingRow().v)), true);
  assert.ok(Number(pendingRow().v) >= Number(firstTs));
});

test('expired pending /pro is cleared and the next text is a normal message', async () => {
  await send(text(80, '/pro'));
  const expired = String(Math.floor(Date.now() / 1000) - (core.PRO_PENDING_TTL + 1));
  fake.sqlite.prepare('UPDATE kv SET v = ? WHERE k = ?').run(expired, pendingKey());
  fake.calls.length = 0;
  fake.fetchCalls.length = 0;
  const r = await send(text(81, 'просто текст'));
  assert.equal(r.delivered, true);
  assert.equal(fake.fetchCalls.length, 1);
  assert.equal(fake.fetchCalls[0].body.message.text, 'просто текст');
  assert.equal(pendingRow(), undefined);
});

test('guest /pro is owner-only with or without a task', async () => {
  fake.sqlite.prepare("UPDATE kv SET v = '222' WHERE k = 'allowed_ids'").run();
  let id = 90;
  for (const raw of ['/pro сделай скрипт бэкапа', '/pro']) {
    fake.calls.length = 0;
    fake.fetchCalls.length = 0;
    const r = await send(text(id++, raw, GUEST));
    assert.deepEqual(r, { command: '/pro', refused: 'owner only' });
    assert.equal(fake.fetchCalls.length, 0);
    assert.equal(count('sendSticker'), 0);
    assert.equal(count('sendMessage'), 1);
    assert.equal(fake.calls.find((c) => c.method === 'sendMessage').params.text, core.OWNER_ONLY_TEXT);
    assert.equal(historyCount(), 0);
    assert.equal(pendingRow(GUEST), undefined);
    assert.equal(pendingRow(OWNER), undefined);
  }
});
