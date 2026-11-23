import test from 'node:test';
import assert from 'node:assert/strict';
import { semanticDocuments, rankByEmbedding } from '../../legacy/src/semantic-search.mjs';
import { allActivityDocuments, candidateCoverage } from '../vector_documents.mjs';

const now = new Date('2026-10-22T04:00:00.000Z');
function item(id, period, claim) {
  const date = period ? { id: 'D', scope: 'activity', text: '活動日期：' + period, images: [] } : null;
  const claimDate = claim ? { id: 'C', scope: 'claim', text: '領獎期間：' + claim, images: [] } : null;
  const reward = { id: 'R', scope: 'method', text: '可獲得椅子「' + id + '」', images: [] };
  const sources = [date, claimDate, reward].filter(Boolean);
  return { id, title: id, sources, local: [date, claimDate].filter(Boolean), images: [], sharedImages: [],
    methods: [{ id: id + '-method', title: 'participation', kind: 'method', sourceIds: sources.map(s => s.id), sharedSourceIds: [], images: [] },
      { id: id + '-reference', kind: 'reference', sourceIds: [], sharedSourceIds: [], images: [] }] };
}

test('all activity states and expired-claim rewards remain candidates', () => {
  const items = [item('active', '2026/10/01 00:00 ~ 2026/10/30 23:59'),
    item('ended', '2026/01/01 00:00 ~ 2026/01/31 23:59'),
    item('future', '2026/11/01 00:00 ~ 2026/11/30 23:59'), item('unknown'),
    item('claim-expired', '2026/10/01 00:00 ~ 2026/10/30 23:59', '2026/10/01 00:00 ~ 2026/10/05 23:59')];
  const all = allActivityDocuments(items, now, {});
  const filtered = semanticDocuments(items, now, {});
  assert.deepEqual(candidateCoverage(all).activity_ids, items.map(i => i.id).sort());
  assert.equal(candidateCoverage(all).method_ids.length, 5);
  assert.ok(!candidateCoverage(all).method_ids.some(id => id.endsWith('reference')));
  assert.ok(all.some(d => d.entry.item.id === 'claim-expired' && d.entry.reward));
  assert.ok(!filtered.some(d => d.entry.item.id === 'claim-expired' && d.entry.reward));
  assert.ok(!filtered.some(d => ['ended', 'future', 'unknown'].includes(d.entry.item.id)));
});

test('overlapping documents preserve every original key, text, and entry', () => {
  const active = item('active', '2026/10/01 00:00 ~ 2026/10/30 23:59');
  active.sources.find(source => source.id === 'R').text += 'x'.repeat(1100);
  const filtered = semanticDocuments([active], now, {});
  const all = allActivityDocuments([active], now, {});
  assert.ok(filtered.length > 0);
  for (const document of filtered) assert.deepEqual(all.find(d => d.key === document.key), document);
});

test('unfiltered documents pass through the existing embedding and ranking implementation', async () => {
  const documents = allActivityDocuments([item('ended', '2026/01/01 00:00 ~ 2026/01/31 23:59')], now, {});
  const requests = [];
  const fetchImpl = async (url, options) => {
    assert.equal(url, 'http://127.0.0.1:11434/api/embed');
    const body = JSON.parse(options.body);
    assert.equal(body.model, 'embeddinggemma');
    assert.equal(body.truncate, false);
    requests.push(body.input);
    return Response.json({ embeddings: body.input.map(() => [1, 0]) });
  };
  const store = { async vectorSearch(model, entries, vector, embed) {
    assert.equal(model, 'embeddinggemma');
    assert.deepEqual(vector, [1, 0]);
    await embed(entries.map(entry => entry.text));
    return [entries.find(entry => entry.entry.method).key];
  } };
  const result = await rankByEmbedding(store, documents, 'historical reward', 'embeddinggemma', fetchImpl);
  assert.equal(result[0].entry.item.id, 'ended');
  assert.equal(result[0].entry.method.id, 'ended-method');
  assert.equal(requests.length, 2);
  assert.deepEqual(requests[0], ['historical reward']);
});
