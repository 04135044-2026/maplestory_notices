// Read-only oracle: frozen backup; no database, network, model or vectors.
import { readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { loadCatalog } from '../eval/node_catalog.mjs';
import { searchCatalog } from '../legacy/src/search.mjs';
import { watchKey, watchVersion } from '../legacy/src/watch.mjs';
const raw = await readFile('data/eval/node-expanded-2026-11-23T09-44-41-593Z.json');
if (createHash('sha256').update(raw).digest('hex') !== '85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad') throw new Error('Snapshot changed');
const files = new Map(JSON.parse(raw).files.map(f => [f.name, Buffer.from(f.data,'base64')]));
const store = {async read(name, encoding) {
  if (!files.has(name)) throw Object.assign(new Error('Missing file'), {code:'ENOENT'});
  return encoding ? files.get(name).toString(encoding) : files.get(name);
}};
const {items,images} = await loadCatalog(store);
const entries = searchCatalog(items,{query:'',status:'',type:''},new Date('2026-10-22T04:00:00.000Z'),images,{includeMethods:true})
  .filter(e => !e.method || e.reward).map(e => ({id:watchKey(e),label:e.reward?.name ?? e.item.title,version:watchVersion(e)}));
await writeFile('tests/fixtures/node_watches.json',JSON.stringify(entries,null,2)+'\n');
console.log(JSON.stringify({activities:items.length,targets:entries.length}));
