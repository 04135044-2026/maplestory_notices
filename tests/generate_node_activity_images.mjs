// Read-only oracle: actual legacy player renderer, no network or database.
import { readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';
import { load } from '../legacy/dependencies.mjs';
import { loadCatalog } from '../eval/node_catalog.mjs';
import { imageKey } from '../legacy/src/images.mjs';

const hash = value => createHash('sha256').update(value).digest('hex');
const bytes = await readFile('data/eval/node-expanded-2026-11-23T09-44-41-593Z.json');
if (hash(bytes) !== '85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad') throw new Error('Snapshot changed');
const files = new Map(JSON.parse(bytes).files.map(f => [f.name, Buffer.from(f.data, 'base64')]));
const store = { async read(name, encoding) {
  if (!files.has(name)) throw Object.assign(new Error('Missing saved file'), {code: 'ENOENT'});
  return encoding ? files.get(name).toString(encoding) : files.get(name);
}};
const source = (await readFile('legacy/src/site.mjs', 'utf8')).replace(
  /from '(\.\/[^']+)'/g, (_, path) => `from '${pathToFileURL(resolve('legacy/src', path)).href}'`);
const { activityDetail, verifiedImageSources } = await import('data:text/javascript;base64,' + Buffer.from(source + '\nexport { activityDetail, verifiedImageSources };').toString('base64'));
const {items, images} = await loadCatalog(store);
const summaries = JSON.parse(files.get('activity-methods.json') ?? '{}').methods ?? {};
const entries = items.map(item => {
  const $ = load(activityDetail(item, new Date('2026-10-22T04:00:00.000Z'), summaries, '', images));
  const figures = scope => $(scope).find('figure').toArray().map(figure => {
    const src = $(figure).find('img').attr('src');
    const record = Object.values(images).find(r => '/images/' + imageKey(r.url) === src || r.url === src);
    return {sha256:record?.version ?? null, url_hash:hash(record?.url ?? src), caption_hash:hash($(figure).find('figcaption').text())};
  });
  return {id:item.id, methods:item.methods.filter(m=>m.kind==='method').map(method=>({
    id:method.id, images:figures($('article').filter((_,node)=>$(node).attr('id')===method.id)),
  })), shared:$('main > div[id^="slot-image-"]').toArray().flatMap(figures),
  verified:verifiedImageSources(item, images).map(s=>({id:s.id, method_id:s.methodId ?? null, text_hash:hash(s.text)}))};
});
await writeFile('tests/fixtures/node_activity_images.json', JSON.stringify({backup_sha256:hash(bytes),entries},null,2)+'\n');
console.log(JSON.stringify({activities:entries.length,methods:entries.flatMap(e=>e.methods).length,
  method_images:entries.flatMap(e=>e.methods.flatMap(m=>m.images)).length,shared_images:entries.flatMap(e=>e.shared).length,
  verified:entries.flatMap(e=>e.verified).length}));
