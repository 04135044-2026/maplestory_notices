import { readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
// Run manually from the project root. Pytest never invokes Node.
import { loadCatalog } from '../eval/node_catalog.mjs';
import { searchCatalog, activityRewards } from '../legacy/src/search.mjs';
import { activityState, timeline } from '../legacy/src/periods.mjs';

const bytes = await readFile('data/eval/node-expanded-2026-11-23T09-44-41-593Z.json');
const sha256 = value => createHash('sha256').update(value).digest('hex');
if (sha256(bytes) !== '85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad') throw new Error('Snapshot changed');
const files = new Map(JSON.parse(bytes).files.map(file => [file.name, Buffer.from(file.data, 'base64')]));
const store = { async read(name, encoding) {
  if (!files.has(name)) throw Object.assign(new Error('Missing saved file'), { code: 'ENOENT' });
  return encoding ? files.get(name).toString(encoding) : files.get(name);
} };
const { items, images } = await loadCatalog(store);
const now = new Date('2026-10-22T04:00:00.000Z');
const identity = ({ item, method, reward }) => [reward ? 'reward' : method ? 'method' : 'activity', item.id, method?.id ?? null, reward ? sha256(JSON.stringify([reward.name, reward.group ?? null])) : null];
// Issue 25 changes only status-only selection. Keep the legacy implementation
// immutable and use its own timelines and ordering for the revised reference.
function expectedSearch(filters, options) {
  if (!filters.status || filters.query || filters.type) return searchCatalog(items, filters, now, images, options);
  return items.flatMap(item => {
    const periods = timeline(item);
    const state = activityState(periods, now);
    if (state === filters.status) return [{ item, periods, state }];
    return item.methods.filter(method => method.kind === 'method').flatMap(method => {
      const periods = timeline(item, method);
      // Retain issue 13's established correction: a parent method cannot borrow
      // a nested child's claim deadline. Only the claim source is restricted.
      if (item.template === 'beanfun-event-layout-v1') {
        const claimSources = item.sources.filter(source => !source.scope?.includes(' › ') || source.scope.split(' › ').at(-1) === method.title ||
          source.rows || !/^(?:領獎|獎勵領取|領取|(?:排行|排名)獎勵可領取)(?:期間|時間|期限|截止)|可領取時間為|可以領取排名獎勵/.test(source.text.replace(/^[^\p{L}\p{N}]+/u, '')));
        periods.claim = timeline({ ...item, sources: claimSources }, method).claim;
      }
      const state = activityState(periods, now);
      return state === filters.status ? [{ item, method, periods, state }] : [];
    });
  });
}
const queries = ['', '星夜馬戲團', '楓之谷學院', '燃燒之城', '社團博覽會', '核心寶石', '椅子', '特殊名譽勳章', '露西妲', '神祕', '附加', '附加方塊', '碎片', '靈魂', '大靈魂', '加速器', '3倍券', '4倍券', '285水', '260水', '249水', '269水', '桑拿', '點裝', '套服', '商店', '服裝', '成長秘藥', '一點都不暈', '墮落城市搖滾樂團', '不存在的測試獎勵', '凱伊', '江湖‧曉之陣方塊椅桌面擺飾', '樂豆點'];
const cases = queries.map(query => ({ query, status: '', type: '' }));
for (const type of ['外觀與收藏', '成長與強化', '貨幣與點數', '其他']) cases.push({ query: '', status: '', type });
for (const status of ['尚未開始', '進行中', '仍可領獎', '尚未開領', '時間待確認', '已結束']) cases.push({ query: '', status, type: '' });
const golden = { backup_sha256: sha256(bytes), fixed_now: now.toISOString(), cases: cases.map(filters => ({ ...filters,
  available: expectedSearch(filters, { onlyAvailable: Boolean(filters.query) }).map(identity),
  all: expectedSearch(filters).map(identity),
})) };
const rewards = items.flatMap(item => item.methods.filter(method => method.kind === 'method').flatMap(method => activityRewards(item, method, images).map(reward => ({ activity_id: item.id, method_id: method.id, ...reward }))));
golden.exceptions = rewards.filter(row => row.activity_id === 'agent-c206bf909997ea0c51d26569').map(row => ({
  identity: ['reward', row.activity_id, row.method_id, sha256(JSON.stringify([row.name, row.group ?? null]))],
  reason: 'missing_model',
}));
if (process.argv.includes('--status-only')) {
  const previous = JSON.parse(await readFile('tests/fixtures/node_name_search.json', 'utf8'));
  const untouched = value => value.cases.filter(c => !c.status || c.query || c.type);
  if (JSON.stringify(untouched(previous)) !== JSON.stringify(untouched(golden)) ||
      JSON.stringify(previous.exceptions) !== JSON.stringify(golden.exceptions) ||
      previous.backup_sha256 !== golden.backup_sha256 || previous.fixed_now !== golden.fixed_now) {
    throw new Error('Non-status reference cases changed');
  }
  previous.cases = previous.cases.map(c => c.status && !c.query && !c.type
    ? golden.cases.find(n => n.status === c.status && !n.query && !n.type) : c);
  await writeFile('tests/fixtures/node_name_search.json', JSON.stringify(previous, null, 2) + '\n');
} else {
  await writeFile('tests/fixtures/node_name_search.json', JSON.stringify(golden, null, 2) + '\n');
}
console.log(JSON.stringify(golden.cases.filter(c => c.status).map(c => ({ status: c.status,
  methods: c.all.filter(row => row[0] === 'method').map(row => {
    const item = items.find(i => i.id === row[1]);
    const method = item.methods.find(m => m.id === row[2]);
    return { activity: item.title, method: method.title, activity_state: activityState(timeline(item), now),
      method_state: c.status, identity: row };
  })
})), null, 2));
