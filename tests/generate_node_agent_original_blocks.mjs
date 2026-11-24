// Regenerate golden hashes using the legacy parser; Python tests do not run Node.
// Run from the project root. Only hashes and counts are written, never source text.
import { readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { loadCatalog } from '../eval/node_catalog.mjs';
import { originalBlocks } from '../legacy/src/original-source.mjs';

const bytes = await readFile('data/eval/node-expanded-2026-11-23T09-44-41-593Z.json');
const sha256 = value => createHash('sha256').update(value).digest('hex');
if (sha256(bytes) !== '85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad') {
  throw new Error('Frozen snapshot SHA-256 mismatch');
}
const backup = JSON.parse(bytes);
const files = new Map(backup.files.map(file => [file.name, Buffer.from(file.data, 'base64')]));
const store = { async read(name, encoding) {
  if (!files.has(name)) throw Object.assign(new Error('Missing file'), { code: 'ENOENT' });
  return encoding ? files.get(name).toString(encoding) : files.get(name);
} };
const canonical = value => Array.isArray(value) ? value.map(canonical)
  : value && typeof value === 'object' ? Object.fromEntries(Object.keys(value).sort()
    .filter(key => !(['colspan', 'rowspan'].includes(key) && (!Number.isFinite(value[key]) || value[key] === 0)))
    .map(key => [key, canonical(value[key])])) : value;
const { items } = await loadCatalog(store);
const agents = items.filter(item => item.template === 'agent-v1');
const snapshots = {};
for (const item of agents) {
  const name = item.discoverySnapshot;
  if (snapshots[name]) continue;
  const blocks = originalBlocks(files.get(name).toString('utf8'), item.officialUrl);
  snapshots[name] = { blocks: blocks.length, sha256: sha256(JSON.stringify(canonical(blocks))) };
}
const result = { backup_sha256: sha256(bytes), activities: agents.length,
  normalization: 'Omit unspecified table spans (Node NaN serialized as null; Python 0). Preserve all IDs, text, images, explicit spans and structure.', snapshots };
await writeFile('tests/fixtures/node_agent_original_blocks.json', JSON.stringify(result, null, 2) + '\n');
console.log(JSON.stringify({ activities: agents.length, snapshots: Object.keys(snapshots).length,
  blocks: Object.values(snapshots).reduce((sum, snapshot) => sum + snapshot.blocks, 0) }));
