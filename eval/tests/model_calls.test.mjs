import test from 'node:test';
import assert from 'node:assert/strict';
import { makeAsk, makeGenerate } from '../model_calls.mjs';

test('a real Gemini HTTP 503 invokes Codex and preserves both attempts', async () => {
  const trace = { model_calls: [] };
  const ask = makeAsk({ provider: 'gemini', settings: { geminiModel: 'test-model', codexModel: 'fallback-model' },
    geminiKey: 'test-not-a-real-key', fetchImpl: async () => new Response('', { status: 503 }),
    codex: async () => ({ result: { ok: true }, model: 'fallback-model', usage: { promptTokenCount: 1 } }),
  }, trace);
  const output = await ask('test', {}, { ok: { type: 'boolean' } });
  assert.equal(output.result.ok, true);
  assert.deepEqual(trace.model_calls.map(call => [call.provider, call.success]), [['gemini', false], ['codex', true]]);
  assert.deepEqual(trace.model_calls[0].http_statuses, [503]);
  assert.equal(trace.model_calls[1].model, 'fallback-model');
});

test('Gemini authentication failures are not disguised as fallback successes', async () => {
  const trace = { model_calls: [] };
  let codexCalls = 0;
  const ask = makeAsk({ provider: 'gemini', settings: { geminiModel: 'test-model' }, geminiKey: 'test-not-a-real-key',
    fetchImpl: async () => new Response('', { status: 401 }), codex: async () => { codexCalls++; },
  }, trace);
  await assert.rejects(() => ask('test', {}, {}));
  assert.equal(codexCalls, 0);
  assert.equal(trace.model_calls.length, 1);
  assert.equal(trace.model_calls[0].success, false);
});

test('organization generation keeps its original instruction instead of adding player-question framing', async () => {
  let received;
  const generate = makeGenerate({ provider: 'codex', settings: { codexModel: 'test-model' },
    codex: async args => { received = args; return { result: { complete: true }, model: 'test-model' }; },
  }, { model_calls: [] });
  await generate('original organization instruction', { title: 'notice' }, { complete: { type: 'boolean' } });
  assert.equal(received.instruction, 'original organization instruction');
  assert.equal(received.parts[0].text, JSON.stringify({ title: 'notice' }));
});
