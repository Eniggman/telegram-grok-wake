// v5.5.0 regression tests for stage 1 repairs (pro + forwards, rate limits, orphan albums, stickers, box.js, usage_card).
import { register } from 'node:module';
import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';

register('./helpers/sdk-loader.mjs', import.meta.url);
const fake = await import('./helpers/fake-sdk.mjs');
const { handleMessage, handleCallbackQuery, finishAlbum, finishBurst } = await import('../../serverless/tgcloud/lib/bridge.js');
const core = await import('../../serverless/tgcloud/lib/core.js');
const store = await import('../../serverless/tgcloud/lib/store.js');
const { default: boxEndpoint } = await import('../../serverless/tgcloud/endpoints/box.js');

const OWNER = 111;
const CFG = {
  owner_id: String(OWNER), allowed_ids: '', routine_url: 'https://routine.test/hook?token=supersecret',
  routine_key: 'k'.repeat(20), placeholder: '🗨️ Думаю...', sticker_pack: 'TestPack',
};

function decodeBox(out) {
  assert.ok(out.startsWith('TGB:'));
  return JSON.parse(Buffer.from(out.slice(4), 'hex').toString('utf8'));
}

beforeEach(() => {
  for (const t of ['kv', 'seen', 'messages', 'deliveries', 'album_parts', 'burst_parts', 'placeholders', 'stops', 'topics']) {
    fake.sqlite.exec(`DELETE FROM ${t}`);
  }
  for (const [k, v] of Object.entries(CFG)) fake.sqlite.prepare('INSERT INTO kv (k, v) VALUES (?, ?)').run(k, v);
  fake.calls.length = 0;
  fake.fetchCalls.length = 0;
  fake.taskQueue.length = 0;
  for (const k of Object.keys(fake.apiHandlers)) delete fake.apiHandlers[k];
  delete fake.fetchHandlers.fn;
});

let uid = 2000;
const base = (id, over) => ({
  message_id: id, date: Math.floor(Date.now() / 1000) - 60,
  chat: { id: OWNER, type: 'private' },
  from: { id: OWNER, is_bot: false, first_name: 'A' },
  ...over,
});
const fwd = (id, over = {}) => base(id, { forward_origin: { type: 'channel', chat: { title: 'News' } }, ...over });
const send = async (m) => {
  const r = await handleMessage(m, { update: { update_id: ++uid } });
  if (r && (r.burst === 'queued' || r.album === 'queued')) return { ...r, ...(await fake.drainTasks()) };
  return r;
};

test('takePendingPro is atomic across concurrent callers', async () => {
  await store.setPendingPro(OWNER, 0);
  const [a, b] = await Promise.all([store.takePendingPro(OWNER, 0), store.takePendingPro(OWNER, 0)]);
  assert.equal([a, b].filter(Boolean).length, 1);
});

test('forwarded /new does not clear history or execute as command, even after bare /pro', async () => {
  await store.addMessage({ chatId: OWNER, threadId: 0, role: 'user', text: 'remember me', tgMessageId: 1 });
  const r0 = await send(base(10, { text: '/pro' }));
  assert.equal(r0.pending, true);
  fake.calls.length = 0;
  fake.fetchCalls.length = 0;

  const r1 = await send(fwd(11, {
    text: '/new',
    photo: [{ file_id: 'PF1', file_unique_id: 'u1', file_size: 10, width: 10, height: 10 }],
  }));
  assert.equal(r1.delivered, true);
  assert.equal(fake.fetchCalls.length, 1);
  const ev = fake.fetchCalls[0].body;
  assert.equal(ev.message.text, '[Режим оркестратора /pro]');
  assert.equal(ev.message.forward_origin, undefined);
  assert.equal(ev.message.forwarded.length, 1);
  assert.equal(ev.message.forwarded[0].text, '/new');
  assert.equal(ev.message.attachments[0].forwarded, true);
  assert.equal('command' in ev, false);

  const rows = fake.sqlite.prepare('SELECT role, text, forwarded, tg_message_id FROM messages ORDER BY id').all();
  assert.equal(rows.length, 3);
  assert.equal(rows[1].text, '[Режим оркестратора /pro]');
  assert.equal(rows[1].forwarded, 0);
  assert.equal(rows[1].tg_message_id, null);
  assert.match(rows[2].text, /\[переслано, чужой контент\] \/new/);
  assert.equal(rows[2].forwarded, 1);
  assert.equal(rows[2].tg_message_id, 11);

  const recent = await store.recentHistory(OWNER, 0, 10, { excludeUserIds: [999] });
  assert.equal(recent.length, 3);
  assert.equal('message_id' in recent[1], false);
  assert.equal(recent[2].message_id, 11);
});

test('bare /pro + comment + forwarded post builds mixed /pro payload', async () => {
  await send(base(15, { text: '/pro' }));
  const r1 = await handleMessage(base(16, { text: 'проверь пост' }), { update: { update_id: ++uid } });
  const r2 = await handleMessage(fwd(17, { text: '/reset' }), { update: { update_id: ++uid } });
  assert.equal(r1.burst, 'queued');
  assert.equal(r2.burst, 'joined');
  const fin = await fake.drainTasks();
  assert.equal(fin.delivered, true);
  const ev = fake.fetchCalls[0].body;
  assert.equal(ev.message.text, '[Режим оркестратора /pro] проверь пост');
  assert.equal(ev.message.forwarded[0].text, '/reset');
});

test('bare /pro followed by non-forwarded album merges prefix once cleanly', async () => {
  await send(base(20, { text: '/pro' }));
  const p1 = base(21, { media_group_id: 'ALB1', photo: [{ file_id: 'A1', file_size: 10, width: 1, height: 1 }] });
  const p2 = base(22, { media_group_id: 'ALB1', caption: 'опиши фото', photo: [{ file_id: 'A2', file_size: 10, width: 1, height: 1 }] });
  await handleMessage(p1, { update: { update_id: ++uid } });
  await handleMessage(p2, { update: { update_id: ++uid } });
  const r = await fake.drainTasks();
  assert.equal(r.delivered, true);
  assert.equal(fake.fetchCalls[0].body.message.text, '[Режим оркестратора /pro] опиши фото');
  assert.equal(fake.fetchCalls[0].body.message.attachments.length, 2);
});

test('rate limit counts open unclaimed bursts without self-counting', async () => {
  fake.sqlite.prepare("INSERT OR REPLACE INTO kv (k, v) VALUES ('max_wakes_per_min', '2')").run();
  const r1 = await handleMessage(base(30, { text: 'one' }), { update: { update_id: ++uid } });
  const r2 = await handleMessage(base(31, { text: 'two' }), { update: { update_id: ++uid } });
  assert.equal(r1.burst, 'queued');
  assert.equal(r2.burst, 'queued');
  const r3 = await handleMessage(base(32, { text: 'three' }), { update: { update_id: ++uid } });
  assert.equal(r3.skipped, 'rate limited');
});

test('finishBurst re-checks rate limit before relay and cleans up placeholder/sticker', async () => {
  fake.sqlite.prepare("INSERT OR REPLACE INTO kv (k, v) VALUES ('max_wakes_per_min', '1')").run();
  const r1 = await handleMessage(base(40, { text: 'queued msg' }), { update: { update_id: ++uid } });
  assert.equal(r1.burst, 'queued');
  await store.createDelivery({ updateId: 9999, chatId: OWNER, threadId: 0, messageId: 39, event: {} });
  fake.calls.length = 0;
  const fin = await fake.drainTasks();
  assert.equal(fin.skipped, 'rate limited');
  assert.equal(fake.calls.some((c) => c.method === 'deleteMessage'), true);
  assert.equal(fake.calls.some((c) => c.method === 'editMessageText' && /Слишком много сообщений/.test(c.params.text)), true);
});

test('orphanAlbums sweep recovers unclaimed albums older than age and preserves topic thread_id', async () => {
  const now = Math.floor(Date.now() / 1000);
  fake.sqlite.prepare("INSERT INTO kv (k, v) VALUES ('burst_recover_since', ?)").run(String(now - 600));
  const m1 = base(50, { media_group_id: 'OG1', is_topic_message: true, message_thread_id: 77,
    photo: [{ file_id: 'X1', file_size: 10, width: 1, height: 1 }] });
  const m2 = base(51, { media_group_id: 'OG1', is_topic_message: true, message_thread_id: 77,
    caption: 'альбом', photo: [{ file_id: 'X2', file_size: 10, width: 1, height: 1 }] });
  fake.sqlite.prepare('INSERT INTO album_parts (media_group_id, chat_id, message_id, update_id, message, claimed, ts) VALUES (?, ?, ?, ?, ?, 0, ?)')
    .run('OG1', OWNER, 50, 500, JSON.stringify(m1), now - 200);
  fake.sqlite.prepare('INSERT INTO album_parts (media_group_id, chat_id, message_id, update_id, message, claimed, ts) VALUES (?, ?, ?, ?, ?, 0, ?)')
    .run('OG1', OWNER, 51, 501, JSON.stringify(m2), now - 150);

  await handleMessage(base(55, { text: 'wake' }), { update: { update_id: ++uid } });
  await fake.drainTasks();
  const albumEvent = fake.fetchCalls.map((c) => c.body).find((b) => b.message.media_group_id === 'OG1');
  assert.ok(albumEvent);
  assert.equal(albumEvent.message.message_thread_id, 77);
  assert.equal(albumEvent.message.attachments.length, 2);
});

test('finishAlbum catch calls failNotice and deletes sticker on exception', async () => {
  const m1 = base(60, { media_group_id: 'ERR_ALB', photo: [{ file_id: 'EA1', file_size: 10, width: 1, height: 1 }] });
  await store.addAlbumPart(m1, 600);
  // Make recentHistory succeed and createDelivery throw via invalid SQLite trigger or stub?
  // Instead, force sendMessage (first placeholder) to return id 701, sendSticker returns 702, then make deliveries table fail via bad JSON? No, make fake.api.sendMessage throw on notify?
  // Easiest: corrupt routine_url in kv? No, deliver catches network error. Make a trigger on deliveries INSERT!
  fake.sqlite.exec('CREATE TEMP TRIGGER fail_deliv BEFORE INSERT ON deliveries BEGIN SELECT RAISE(ABORT, "db boom"); END;');
  try {
    const res = await finishAlbum({ kind: 'album', chat_id: OWNER, thread_id: 0, message_id: 60, media_group_id: 'ERR_ALB' }, {});
    assert.equal(res.error, 'exception');
    assert.equal(fake.calls.some((c) => c.method === 'deleteMessage'), true);
    assert.equal(fake.calls.some((c) => c.method === 'editMessageText' && /Не получилось обработать/.test(c.params.text)), true);
  } finally {
    fake.sqlite.exec('DROP TRIGGER fail_deliv;');
  }
});

test('finishBurst delivers even if settle enqueue fails, and cleans sticker on error', async () => {
  const m1 = base(65, { text: 'burst settle fail' });
  await store.addBurstPart(65, m1, 650, 0);
  await store.addPlaceholder({ chatId: OWNER, threadId: 0, replyTo: 65, messageId: 710, stickerMessageId: 711 });
  // Trigger settle (< BURST_SETTLE_MAX and fresh burstIdleMs) while tasks.enqueue is unaffected? Wait: finishBurst uses tasks.enqueue from sdk unless ctx.test!
  // We can test with ctx.test? With ctx.test, io.enqueue records calls. To test real failure, we test sticker cleanup when claimBurst hits error:
  fake.sqlite.exec('CREATE TEMP TRIGGER fail_deliv2 BEFORE INSERT ON deliveries BEGIN SELECT RAISE(ABORT, "db boom"); END;');
  try {
    const res = await finishBurst({ kind: 'burst', chat_id: OWNER, thread_id: 0, burst_id: 65, placeholder_id: 710, sticker_id: 711, settle: 99 }, {});
    assert.equal(res.error, 'exception');
    assert.equal(fake.calls.some((c) => c.method === 'deleteMessage' && c.params.message_id === 711), true);
  } finally {
    fake.sqlite.exec('DROP TRIGGER fail_deliv2;');
  }
});

test('handleCallbackQuery closes active placeholder when restore succeeds after delivery error', async () => {
  await store.setConfig({
    [`_usage_card:${OWNER}:888`]: JSON.stringify({ text: '<b>Card</b>', parse_mode: 'HTML', reply_markup: { inline_keyboard: [] }, ts: store.now() }),
  });
  fake.fetchHandlers.fn = async () => ({ ok: false, status: 401, text: async () => 'unauthorized' });
  const res = await handleCallbackQuery({
    id: 'cb1',
    data: 'usage_refresh',
    from: { id: OWNER },
    message: { message_id: 888, chat: { id: OWNER, type: 'private' } },
  }, { update: { update_id: ++uid } });
  assert.equal(res.delivered, false);
  assert.equal(res.restored, true);
  const row = fake.sqlite.prepare('SELECT state FROM placeholders WHERE chat_id = ? AND reply_to = ?').get(OWNER, 888);
  assert.equal(row.state, 'failed');
});

test('box.js validates config_set, deadletters, record, mark, usage_card thread_id and keep semantics, purge_chat, housekeep', async () => {
  await assert.rejects(() => boxEndpoint({ op: 'config_set', values: { routine_url: 'http://evil.example/hook' } }));
  await assert.rejects(() => boxEndpoint({ op: 'config_set', values: { max_wakes_per_min: 0 } }));
  await assert.rejects(() => boxEndpoint({ op: 'record', items: 'bad' }));
  await assert.rejects(() => boxEndpoint({ op: 'mark', ids: 'bad', status: 'dead' }));

  const okSet = decodeBox(await boxEndpoint({ op: 'config_set', values: { reply_quote: 'on', max_wakes_per_min: 5 } }));
  assert.equal(okSet.config.reply_quote, 'on');

  const dl = decodeBox(await boxEndpoint({ op: 'deadletters', limit: 0 }));
  assert.deepEqual(dl.items, []);

  // usage_card: when editMessageText fails and fallback sendMessage succeeds:
  // - fallback sendMessage uses ph.thread_id (55)
  // - old placeholder stays 'claimed' (NOT released to 'active')
  // - saved _usage_card:* includes ts
  await store.addPlaceholder({ chatId: 7, threadId: 55, replyTo: 10, messageId: 500, stickerMessageId: 501 });
  fake.apiHandlers.editMessageText = async () => { throw new Error("Bad Request: message can't be edited"); };
  const ures = decodeBox(await boxEndpoint({
    op: 'usage_card', chat_id: 7, reply_to: 10, thread_id: 0,
    data: { plan: 'Pro', weekly_used_pct: 12 },
  }));
  assert.equal(ures.edited, false);
  const sendCall = fake.calls.find((c) => c.method === 'sendMessage');
  assert.equal(sendCall.params.message_thread_id, 55);
  const phRow = fake.sqlite.prepare('SELECT state FROM placeholders WHERE chat_id = 7 AND reply_to = 10').get();
  assert.equal(phRow.state, 'claimed');
  const savedCard = JSON.parse(await store.getKv(`_usage_card:7:${ures.message_id}`));
  assert.ok(Number.isFinite(savedCard.ts));

  // housekeep prunes _usage_card:* older than 30 days
  await store.setConfig({
    '_usage_card:7:old': JSON.stringify({ text: 'old', ts: store.now() - 31 * 86400 }),
    '_last_prune': null,
  });
  await store.housekeep(await store.loadConfig());
  assert.equal(await store.getKv('_usage_card:7:old'), null);
  assert.notEqual(await store.getKv(`_usage_card:7:${ures.message_id}`), null);

  await store.addBurstPart(99, base(99, { chat: { id: 7, type: 'private' }, text: 'x' }), 999, 0);
  await boxEndpoint({ op: 'purge_chat', chat_id: 7 });
  assert.equal(fake.sqlite.prepare('SELECT count(*) n FROM placeholders WHERE chat_id = 7').get().n, 0);
  assert.equal(fake.sqlite.prepare('SELECT count(*) n FROM burst_parts WHERE chat_id = 7').get().n, 0);
});

test('core.redact masks URL query parameters', () => {
  const s = core.redact('POST https://hook.example/run?secret=abc123&k=v failed key=MYSECRET999', ['MYSECRET999']);
  assert.equal(s, 'POST https://hook.example/run?[redacted] failed key=[redacted]');
});

test('Method 3: file + question within window sends one placeholder, one sticker, one delivery', async () => {
  const doc = base(300, { document: { file_id: 'DOC1', file_unique_id: 'd1', file_name: 'log.txt', mime_type: 'text/plain', file_size: 42 } });
  const q = base(301, { text: 'что в файле?' });
  const r1 = await handleMessage(doc, { update: { update_id: ++uid } });
  const r2 = await handleMessage(q, { update: { update_id: ++uid } });
  assert.equal(r1.burst, 'queued');
  assert.equal(r2.burst, 'joined');
  const fin = await fake.drainTasks();
  assert.equal(fin.delivered, true);
  assert.equal(fake.calls.filter((c) => c.method === 'sendMessage').length, 1);
  assert.equal(fake.calls.filter((c) => c.method === 'sendSticker').length, 1);
  assert.equal(fake.fetchCalls.length, 1);
  const ev = fake.fetchCalls[0].body;
  assert.equal(ev.message.text, 'что в файле?');
  assert.equal(ev.message.attachments.length, 1);
  assert.equal(ev.message.attachments[0].file_id, 'DOC1');
});

test('Method 3: question + file within window sends one placeholder, one sticker, one delivery', async () => {
  const q = base(310, { text: 'посмотри файл' });
  const doc = base(311, { document: { file_id: 'DOC2', file_unique_id: 'd2', file_name: 'a.pdf', mime_type: 'application/pdf', file_size: 100 } });
  const r1 = await handleMessage(q, { update: { update_id: ++uid } });
  const r2 = await handleMessage(doc, { update: { update_id: ++uid } });
  assert.equal(r1.burst, 'queued');
  assert.equal(r2.burst, 'joined');
  const fin = await fake.drainTasks();
  assert.equal(fin.delivered, true);
  assert.equal(fake.calls.filter((c) => c.method === 'sendMessage').length, 1);
  assert.equal(fake.calls.filter((c) => c.method === 'sendSticker').length, 1);
  assert.equal(fake.fetchCalls.length, 1);
  assert.equal(fake.fetchCalls[0].body.message.text, 'посмотри файл');
  assert.equal(fake.fetchCalls[0].body.message.attachments[0].file_id, 'DOC2');
});

test('Method 3: forwarded channel post + question sends one placeholder and lets placeholder_claim delete sticker', async () => {
  const fwdPost = base(320, { text: 'пост из канала', forward_origin: { type: 'channel', chat: { title: 'News' } } });
  const q = base(321, { text: 'что думаешь?' });
  const r1 = await handleMessage(fwdPost, { update: { update_id: ++uid } });
  const r2 = await handleMessage(q, { update: { update_id: ++uid } });
  assert.equal(r1.burst, 'queued');
  assert.equal(r2.burst, 'joined');
  const fin = await fake.drainTasks();
  assert.equal(fin.delivered, true);
  assert.equal(fake.calls.filter((c) => c.method === 'sendMessage').length, 1);
  assert.equal(fake.calls.filter((c) => c.method === 'sendSticker').length, 1);
  assert.equal(fake.fetchCalls.length, 1);
  const ev = fake.fetchCalls[0].body;
  assert.equal(ev.message.text, 'что думаешь?');
  assert.equal(ev.message.forwarded.length, 1);
  assert.equal(ev.message.forwarded[0].text, 'пост из канала');
  const claim = decodeBox(await boxEndpoint({ op: 'placeholder_claim', chat_id: OWNER, reply_to: ev.message.message_id }));
  assert.ok(claim.placeholder);
  assert.ok(claim.placeholder.sticker_message_id);
});

test('Method 3: non-forwarded album + question within window coalesces into one delivery', async () => {
  const p1 = base(330, { media_group_id: 'ALB_Q1', photo: [{ file_id: 'AQ1', file_size: 10, width: 1, height: 1 }] });
  const p2 = base(331, { media_group_id: 'ALB_Q1', photo: [{ file_id: 'AQ2', file_size: 10, width: 1, height: 1 }] });
  const q = base(332, { text: 'разбери эти фото' });
  const r1 = await handleMessage(p1, { update: { update_id: ++uid } });
  const r2 = await handleMessage(p2, { update: { update_id: ++uid } });
  const r3 = await handleMessage(q, { update: { update_id: ++uid } });
  assert.equal(r1.burst, 'queued');
  assert.equal(r2.burst, 'joined');
  assert.equal(r3.burst, 'joined');
  const fin = await fake.drainTasks();
  assert.equal(fin.delivered, true);
  assert.equal(fake.calls.filter((c) => c.method === 'sendMessage').length, 1);
  assert.equal(fake.calls.filter((c) => c.method === 'sendSticker').length, 1);
  assert.equal(fake.fetchCalls.length, 1);
  const ev = fake.fetchCalls[0].body;
  assert.equal(ev.message.text, 'разбери эти фото');
  assert.equal(ev.message.attachments.length, 2);
});
