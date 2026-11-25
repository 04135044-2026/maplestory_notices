// Offline oracle only: no database, HTTP requests, model calls, or vectors.
import { readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { loadCatalog } from '../eval/node_catalog.mjs';
import { activityTracking } from '../legacy/src/tracking.mjs';
import { saveAnnouncement } from '../legacy/src/discovery.mjs';

const raw = await readFile('data/eval/node-expanded-2026-11-23T09-44-41-593Z.json');
if (createHash('sha256').update(raw).digest('hex') !== '85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad') throw new Error('Snapshot changed');
const files = new Map(JSON.parse(raw).files.map(f => [f.name, Buffer.from(f.data, 'base64')]));
const store = { async read(name, encoding) {
  if (!files.has(name)) throw Object.assign(new Error('Missing file'), {code: 'ENOENT'});
  return encoding ? files.get(name).toString(encoding) : files.get(name);
}};
const {items, registry} = await loadCatalog(store);
const now = new Date('2026-10-22T04:00:00.000Z');
const tracking = items.map(item => ({id: item.id, ...activityTracking(item, now)}));
await writeFile('tests/fixtures/node_tracking.json', JSON.stringify(tracking, null, 2) + '\n');
const entry = Object.values(registry.entries).find(e => e.kind === 'related');
const html = files.get(entry.snapshot).toString('utf8');
const saved = await saveAnnouncement(entry, items, async () => ({title: entry.title, html}), async () => {}, entry, now);
const matches = (saved?.matches ?? []).map(block => ({id: block.id, text_sha256: createHash('sha256').update(block.text).digest('hex'), activities: block.activities.map(a => a.id)}));
await writeFile('tests/fixtures/node_related_matches.json', JSON.stringify({notice_id: entry.id, matches}, null, 2) + '\n');
console.log(JSON.stringify({activities: tracking.length, tracked: tracking.filter(a => a.track).length, related_notice: entry.id, related_blocks: matches.length}));
