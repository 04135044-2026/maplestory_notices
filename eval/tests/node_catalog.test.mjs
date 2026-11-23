import test from 'node:test';
import assert from 'node:assert/strict';
import { canonicalCitations, tagOriginalSources, originalSourceId } from '../node_catalog.mjs';
import { answerPlayer } from '../../legacy/src/player-assist.mjs';

test('table row citations retain their original block identity', () => {
  const item = { id: 'activity', sources: [{ id: 'B21', text: 'header | row 1' }] };
  const result = { facts: [{ sources: [{ id: 'Q2', text: 'header | row 2', [originalSourceId]: 'B21' }] }] };
  assert.deepEqual(canonicalCitations(result, item), [
    { runtime_id: 'Q2', activity_id: 'activity', source_id: 'B21', kind: 'original-block' },
  ]);
});

test('citation mapping fails rather than guessing when evidence differs', () => {
  assert.throws(() => canonicalCitations({ facts: [{ sources: [{ id: 'Q1', text: 'changed' }] }] },
    { id: 'activity', sources: [{ id: 'B1', text: 'original' }] }), /Cannot map/);
});

test('identity tags survive real evidence selection without changing model input', async () => {
  const item = { id: 'activity', title: 'Example', local: [], sources: [
    { id: 'B21', text: 'reward information', scope: 'method', images: [] },
  ], methods: [{ id: 'method', title: 'Obtain reward', kind: 'method', sourceIds: ['B21'], sharedSourceIds: [] }] };
  const inputs = [];
  const ask = async (_instruction, input) => { inputs.push(JSON.stringify(input)); return { result: {
    facts: [{ text: 'fact', sources: [input.sources[0].id] }], incomplete: false,
  } }; };
  const original = await answerPlayer(item, 'reward', ask);
  const tagged = tagOriginalSources(item, []);
  const result = await answerPlayer(tagged.item, 'reward', ask);
  assert.equal(inputs[0], inputs[1]);
  assert.equal(JSON.stringify(original), JSON.stringify(result));
  assert.equal(canonicalCitations(result, item)[0].source_id, 'B21');
});
