// Offline oracle: saved snapshot only; pytest never runs this script.
import { readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { loadCatalog } from '../eval/node_catalog.mjs';
import { reviewDocument, manualActivity, mergeManual } from '../legacy/src/review.mjs';

const raw = await readFile('data/eval/node-expanded-2026-11-23T09-44-41-593Z.json');
if (createHash('sha256').update(raw).digest('hex') !== '85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad') throw new Error('Snapshot changed');
const files = new Map(JSON.parse(raw).files.map(f => [f.name, Buffer.from(f.data, 'base64')]));
const store = {async read(name, encoding) {
  if (!files.has(name)) throw Object.assign(new Error('Missing file'), {code:'ENOENT'});
  return encoding ? files.get(name).toString(encoding) : files.get(name);
}};
const {items, registry} = await loadCatalog(store);
const entries = Object.values(registry.entries);
const notices = [
  entries.find(e => e.kind === 'version' && e.url.includes('eventAdId=') && !e.url.includes('eventAdId=19129')),
  entries.find(e => e.kind === 'version' && e.url.includes('eventAdId=19129')),
];
export const project = list => list.map(a => ({
  id:a.id, title:a.title, images:a.images ?? [], sharedImages:a.sharedImages ?? [],
  sources:a.sources.map(s => ({id:s.id,scope:s.scope ?? ''})),
  methods:a.methods.map(m => ({id:m.id,title:m.title,kind:m.kind,
    sourceIds:m.sourceIds ?? [],sharedSourceIds:m.sharedSourceIds ?? [],images:m.images ?? []})),
}));
const canonical = value => Array.isArray(value) ? value.map(canonical)
  : value && typeof value === 'object' ? Object.fromEntries(Object.keys(value).sort().map(k => [k,canonical(value[k])])) : value;
const hash = value => createHash('sha256').update(JSON.stringify(canonical(value))).digest('hex');
const cases = [];
for (const notice of notices) {
  if (!notice?.snapshot) throw new Error('Oracle requires both notice types');
  const html = files.get(notice.snapshot).toString('utf8');
  const document = reviewDocument(html);
  const automatic = items.filter(a => a.officialUrl === notice.url);
  const own = [...new Set([document.blocks[1]?.id, document.blocks.find(b => b.images.length)?.id, document.blocks.find(b => b.rows)?.id].filter(Boolean))];
  const shared = document.blocks.filter(b => !own.includes(b.id)).slice(0,1).map(b => b.id);
  const input = {fingerprint:[document.fingerprint],title:['人工對照活動'],method:['人工對照方法'],own,shared};
  const form = new URLSearchParams();
  for (const [key,values] of Object.entries(input)) for (const value of values) form.append(key,value);
  const manual = manualActivity(document,form,automatic,notice);
  const merged = mergeManual(structuredClone(automatic),[manual]);
  cases.push({notice_id:notice.id,input,activity_id:manual.id,method_id:manual.methods[0].id,
    manual_sha256:hash(project([manual])),merged_sha256:hash(project(merged))});
}
await writeFile('tests/fixtures/node_manual_split.json',JSON.stringify(cases,null,2)+'\n');
console.log(JSON.stringify(cases.map(c => ({notice_id:c.notice_id,activity_id:c.activity_id}))));
