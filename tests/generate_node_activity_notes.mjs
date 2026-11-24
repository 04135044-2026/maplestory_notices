// Manual, read-only oracle generation. Pytest consumes hashes and never runs Node.
import { readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';
import { load } from '../legacy/dependencies.mjs';
import { loadCatalog } from '../eval/node_catalog.mjs';
import { timeline, activityState } from '../legacy/src/periods.mjs';
import { methodContext, methodFields } from '../legacy/src/catalog.mjs';
import { summaryForDisplay } from '../legacy/src/incremental.mjs';

const hash = value => createHash('sha256').update(value).digest('hex');
const bytes = await readFile('data/eval/node-expanded-2026-11-23T09-44-41-593Z.json');
if (hash(bytes) !== '85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad') throw new Error('Snapshot changed');
const files = new Map(JSON.parse(bytes).files.map(f => [f.name, Buffer.from(f.data, 'base64')]));
const store = { async read(name, encoding) {
  if (!files.has(name)) throw Object.assign(new Error('Missing saved file'), {code: 'ENOENT'});
  return encoding ? files.get(name).toString(encoding) : files.get(name);
}};
// Export the actual private renderer from an in-memory copy, changing only import URLs.
const source = (await readFile('legacy/src/site.mjs', 'utf8')).replace(
  /from '(\.\/[^']+)'/g, (_, path) => `from '${pathToFileURL(resolve('legacy/src', path)).href}'`);
const { activityDetail } = await import('data:text/javascript;base64,' + Buffer.from(source + '\nexport { activityDetail };').toString('base64'));
const {items, images} = await loadCatalog(store);
const summaries = JSON.parse(files.get('activity-methods.json') ?? '{}').methods ?? {};
const now = new Date('2026-10-22T04:00:00.000Z');
const periodLabels = ['參加期間', '開領時間', '領獎期限', '效果到期'];
const rawRows = [];
const entries = items.map(item => {
  const html = activityDetail(item, now, summaries, '', images);
  const $ = load(html);
  const rows = dl => $(dl).children('dt').toArray().flatMap(dt => {
    const label = $(dt).text();
    return $(dt).nextUntil('dt', 'dd').toArray().map(dd => {
      const cell = $(dd).clone(); cell.find('a,p').remove();
      const text = cell.text().trim();
      rawRows.push({activity:item.id,method:$(dl).closest('article').attr('id')??null,label,text});
      const href = $(dd).find('a').first().attr('href');
      let source = href?.split('#')[1] ?? null;
      if (!periodLabels.includes(label) && !source) {
        const method = item.methods.find(m => m.id === $(dl).closest('article').attr('id'));
        const saved = summaries[method?.id];
        const displayed = saved ? summaryForDisplay(saved, methodContext(item,method)) : {};
        const fact = (displayed[Object.keys(methodFields).find(key=>methodFields[key]===label)]??[]).find(f => f.text === text);
        source = fact?.source ?? null;
      }
      return {label, text_hash:hash(text), source_id:source, is_fact: Boolean(href && !href.startsWith('/activities/'))};
    });
  });
  const activityRows = rows($('main > dl').first());
  return {id:item.id, title_hash:hash(item.title), official_url_hash:hash($('.official-button').first().attr('href')), state:activityState(timeline(item), now),
    eligibility:activityRows.filter(r => r.label === '參加資格').map(({is_fact,...r})=>r),
    periods:activityRows.filter(r => periodLabels.includes(r.label)).map(({source_id,is_fact,...r})=>r),
    methods:item.methods.filter(m => m.kind === 'method').map(method => {
      const node = $('article').filter((_,el)=>$(el).attr('id')===method.id);
      const all = rows(node.children('dl'));
      return {id:method.id, state:activityState(timeline(item,method),now),
        periods:all.filter(r=>periodLabels.includes(r.label)&&!r.is_fact).map(({source_id,is_fact,...r})=>r),
        facts:all.filter(r=>!periodLabels.includes(r.label)||r.is_fact).map(({is_fact,...r})=>r)};
    })};
});
const corrections = JSON.parse(files.get('source-corrections.json') ?? '{}');
await writeFile('tests/fixtures/node_activity_notes.json', JSON.stringify({backup_sha256:hash(bytes),fixed_now:now.toISOString(),
  corrections:Object.keys(corrections).length, related:items.filter(i=>i.relatedNotices?.length).map(i=>i.id), entries},null,2)+'\n');
console.log(JSON.stringify({activities:entries.length,methods:entries.flatMap(e=>e.methods).length,facts:entries.flatMap(e=>e.methods.flatMap(m=>m.facts)).length}));
await writeFile('.scratch/python-rewrite/issue14-node-raw.json',JSON.stringify(rawRows,null,2));
