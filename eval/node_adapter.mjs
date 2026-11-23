import { createServer } from 'node:http';
import { randomUUID, createHash } from 'node:crypto';
import { readFile, writeFile, appendFile, mkdir, mkdtemp, readdir } from 'node:fs/promises';
import { resolve, join } from 'node:path';
import { parseArgs } from 'node:util';
import { pg, load } from '../legacy/dependencies.mjs';
import { restoreBackup } from '../legacy/src/backup.mjs';
import { openPostgresStore } from '../legacy/src/postgres-store.mjs';
import { website } from '../legacy/src/site.mjs';
import { searchCatalog } from '../legacy/src/search.mjs';
import { semanticDocuments, semanticSearch, rankByEmbedding, ollamaEmbeddings } from '../legacy/src/semantic-search.mjs';
import { semanticKeywords } from '../legacy/src/search-terms.mjs';
import { answerPlayer } from '../legacy/src/player-assist.mjs';
import { createCodexGenerator } from '../legacy/src/codex.mjs';
import { analyzeSnapshot } from '../legacy/src/notice-analysis.mjs';
import { loadCatalog, verifiedImageSources, serializeEntry, canonicalCitations, tagOriginalSources } from './node_catalog.mjs';
import { makeAsk, makeGenerate } from './model_calls.mjs';
import { allActivityDocuments, candidateCoverage } from './vector_documents.mjs';

const { values } = parseArgs({ options: {
  snapshot: { type: 'string', default: 'data/eval/node-expanded-2026-11-23T09-44-41-593Z.json' },
  'snapshot-sha256': { type: 'string', default: '85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad' },
  'fixed-now': { type: 'string', default: '2026-10-22T04:00:00.000Z' },
  'organization-manifest': { type: 'string', default: 'data/eval/issue08-expanded-manifest.json' },
  'organization-calls': { type: 'string', default: 'data/eval/issue08-model-calls.json' },
  provider: { type: 'string' }, model: { type: 'string' },
  port: { type: 'string', default: '0' },
  'search-only': { type: 'boolean', default: false },
  'run-label': { type: 'string', default: 'eval06' },
} });
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
const clock = new Date(values['fixed-now']);
if (!Number.isFinite(+clock)) throw new Error('Invalid fixed clock');
const embeddingModel = process.env.MAPLE_EMBEDDING_MODEL || 'embeddinggemma';
const bytes = await readFile(values.snapshot);
if (sha256(bytes) !== values['snapshot-sha256']) throw new Error('Frozen snapshot SHA-256 mismatch');
const backup = JSON.parse(bytes);
const connectionString = process.env.MAPLE_TEST_DATABASE_URL;
let target;
try { target = new URL(connectionString); } catch { throw new Error('Configure MAPLE_TEST_DATABASE_URL for maple_test'); }
if (target.hostname !== '127.0.0.1' || target.port !== '5433' || target.pathname !== '/maple_test') {
  throw new Error('Evaluation is restricted to 127.0.0.1:5433/maple_test');
}
// Keep database credentials out of provider child processes and HTTP metadata.
delete process.env.MAPLE_TEST_DATABASE_URL;
delete process.env.MAPLE_DATABASE_URL;
if (!/^[a-z][a-z0-9-]{0,19}$/.test(values['run-label'])) throw new Error('Invalid run label');
const namespace = values['run-label'] + '-' + randomUUID();
await mkdir('data/eval', { recursive: true });
const directory = await mkdtemp(resolve('data/eval/' + values['run-label'] + '-node-'));
await restoreBackup(directory, backup);
const store = await openPostgresStore({ connectionString, namespace });
await store.importBackup(backup);
const { items, images, preferences, registry } = await store.run(() => loadCatalog(store));
const provider = values.provider ?? preferences.provider ?? 'gemini';
if (!['gemini', 'codex'].includes(provider)) throw new Error('Use a cloud generator: gemini or codex');
const settings = { ...preferences, provider };
if (values.model) settings[provider === 'codex' ? 'codexModel' : 'geminiModel'] = values.model;
if (provider === 'codex' && !settings.codexModel) settings.codexModel = 'gpt-6.1-sol';
const codex = values['search-only'] ? async () => { throw new Error('Generation is disabled'); } : createCodexGenerator();
let ollamaAvailable = true;
const auditFile = join(directory, 'requests.jsonl');
const model = settings[provider === 'codex' ? 'codexModel' : 'geminiModel'] || process.env.GEMINI_MODEL;
async function checkOllama() {
  try {
    const response = await fetch('http://127.0.0.1:11434/api/tags', { signal: AbortSignal.timeout(4000) });
    if (!response.ok) throw new Error('Ollama tags request failed');
    ollamaAvailable = true;
  } catch {
    ollamaAvailable = false;
    throw Object.assign(new Error('Ollama is unavailable; ask the maintainer to start it'), { code: 'OLLAMA_UNAVAILABLE', status: 503 });
  }
}
await checkOllama();
await ollamaEmbeddings(embeddingModel, ['evaluation preflight']);

// Confirm this adapter's private catalog loader agrees with the real website.
const deny = async () => { throw new Error('Official-source fetching is disabled during evaluation'); };
const originalSite = website({ dir: directory, store, now: () => new Date(clock), enableSchedule: false,
  enableNoticeAnalysis: false, openAnnouncementPages: deny, fetchSource: deny, fetchAnnouncement: deny });
await new Promise(resolve => originalSite.listen(0, '127.0.0.1', resolve));
let parity;
try {
  const response = await fetch('http://127.0.0.1:' + originalSite.address().port + '/activities');
  if (!response.ok) throw new Error('Restored Node website did not return an activity list');
  const $ = load(await response.text());
  const ids = [...new Set($('.activity-grid h3 a').map((_, element) => $(element).attr('href').split('/')[2].split('#')[0]).get())].sort();
  if (JSON.stringify(ids) !== JSON.stringify(items.map(item => item.id).sort())) throw new Error('Adapter catalog differs from the Node website');
  parity = { activities: ids.length, methods: items.reduce((sum, item) => sum + item.methods.filter(method => method.kind === 'method').length, 0), website_ids_equal: true };
} finally { await new Promise(resolve => originalSite.close(resolve)); }

const organizationBytes = await readFile(values['organization-manifest']);
const organization = JSON.parse(organizationBytes);
const organizationCallsBytes = await readFile(values['organization-calls']);
const organizationCalls = JSON.parse(organizationCallsBytes);
if (organization.sha256 !== sha256(bytes)) throw new Error('Organization baseline uses a different snapshot');
const organizationSources = organization.source.imports.filter(entry => entry.kind === 'version');
if (organizationSources.length !== 17) throw new Error('Organization baseline must contain the frozen 17 sources');
const organizationBaseline = {
  mode: 'reuse-issue08', counts: { complete: organizationSources.filter(s => s.analysis.state === 'done').length,
    partial: organizationSources.filter(s => s.analysis.state === 'partial').length,
    failed: organizationSources.filter(s => s.analysis.state === 'failed').length },
  timeouts: organizationCalls.filter(call => call.error?.code === 'MODEL_CONNECTION_FAILED').length,
  sources: organizationSources.map(s => ({ id: s.id, title: s.title, state: s.analysis.state,
    provider: s.analysis.settings?.provider, model: s.analysis.settings?.codexModel })),
  manifest_sha256: sha256(organizationBytes), calls_sha256: sha256(organizationCallsBytes),
};
const implementationFiles = ['eval/node_adapter.mjs', 'eval/node_catalog.mjs', 'eval/model_calls.mjs', 'eval/vector_documents.mjs', 'legacy/dependencies.mjs', 'legacy/package.json', 'legacy/package-lock.json',
  ...(await readdir('legacy/src')).filter(name => name.endsWith('.mjs')).sort().map(name => 'legacy/src/' + name)];
const implementationHash = createHash('sha256');
for (const path of implementationFiles) implementationHash.update(path + '\0').update(await readFile(path));
const info = { schema_version: 1, system: 'node-original-functions', node_version: process.version,
  implementation_sha256: implementationHash.digest('hex'),
  snapshot_sha256: sha256(bytes), fixed_now: values['fixed-now'],
  provider: values['search-only'] ? null : provider, model: values['search-only'] ? null : model,
  generation_enabled: !values['search-only'],
  embedding_model: embeddingModel, ollama_available: true, parity,
  namespace, isolated_directory: directory,
  candidate_pools: {
    vector: candidateCoverage(semanticDocuments(items, clock, images)),
    'vector-all': candidateCoverage(allActivityDocuments(items, clock, images)),
  },
  organization_baseline: organizationBaseline,
  organization_sources: organizationSources.map(s => ({ id: s.id, title: s.title })),
};
await writeFile(join(directory, 'info.json'), JSON.stringify(info, null, 2));

function traceFetch(trace) {
  return async (url, options) => {
    trace.embedding_calls++;
    try { return await fetch(url, options); }
    catch {
      ollamaAvailable = false;
      throw Object.assign(new Error('Ollama connection failed'), { code: 'OLLAMA_UNAVAILABLE', status: 503 });
    }
  };
}

function askFor(trace) {
  return makeAsk({ provider, settings, codex, geminiKey: process.env.GEMINI_API_KEY }, trace);
}

async function search(body, trace) {
  const documents = body.mode === 'vector-all' ? allActivityDocuments(items, clock, images) : semanticDocuments(items, clock, images);
  let entries, path;
  if (body.mode === 'keyword') {
    entries = searchCatalog(items, { query: body.question, status: '', type: '' }, clock, images);
    path = 'keyword';
  } else if (body.mode === 'vector' || body.mode === 'vector-all') {
    entries = (await rankByEmbedding(store, documents, body.question, embeddingModel, traceFetch(trace))).map(d => d.entry);
    path = body.mode;
  } else if (body.mode === 'semantic') {
    path = semanticKeywords(documents, body.question).length ? 'keyword' : 'vector';
    entries = (await semanticSearch(store, documents, body.question, embeddingModel, traceFetch(trace))).map(d => d.entry);
  } else throw Object.assign(new Error('Unknown search mode'), { status: 400 });
  if (!ollamaAvailable) throw Object.assign(new Error('Ollama disconnected'), { code: 'OLLAMA_UNAVAILABLE', status: 503 });
  return { results: entries.map(serializeEntry), not_found: entries.length === 0, retrieval_path: path,
    candidate_pool: body.mode === 'vector-all' ? 'vector-all' : 'vector' };
}

async function answer(body, trace) {
  const item = items.find(item => item.id === body.activity_id);
  if (!item) throw Object.assign(new Error('Unknown activity context'), { status: 404 });
  const rankEvidence = async (candidates, query) => {
    try { return await rankByEmbedding(store, candidates, query, embeddingModel, traceFetch(trace)); }
    catch (error) { if (!ollamaAvailable) throw error; return []; }
  };
  const imageSources = verifiedImageSources(item, images);
  // Enumerable symbols survive the original object spreads but are not JSON/model input.
  const tagged = tagOriginalSources(item, imageSources);
  const result = await answerPlayer(tagged.item, body.question, askFor(trace), tagged.imageSources, rankEvidence);
  if (!ollamaAvailable) throw Object.assign(new Error('Ollama disconnected'), { code: 'OLLAMA_UNAVAILABLE', status: 503 });
  return { activity_id: item.id, facts: result.facts.map(f => ({ text: f.text, runtime_source_ids: f.sources.map(s => s.id) })),
    citations: canonicalCitations(result, item, imageSources), incomplete: result.incomplete,
    refused: result.facts.length === 0, metadata: result.metadata ?? null };
}

async function organize(body, trace) {
  const entry = registry.entries[body.source_id];
  if (!organizationSources.some(source => source.id === body.source_id) || !entry) throw Object.assign(new Error('Unknown frozen organization source'), { status: 404 });
  try {
    const generate = makeGenerate({ provider, settings, codex, geminiKey: process.env.GEMINI_API_KEY }, trace);
    const output = await analyzeSnapshot(await store.read(entry.snapshot, 'utf8'), entry, generate);
    return { source_id: entry.id, state: output.complete ? 'complete' : 'partial', timed_out: false, output };
  } catch (error) {
    return { source_id: entry.id, state: 'failed', timed_out: trace.model_calls.some(call =>
      call.transport_error?.name === 'TimeoutError' || (call.error?.code === 'MODEL_CONNECTION_FAILED' && call.elapsed_ms >= 180000)),
      error: { code: error.code, message: error.message, stack: error.stack } };
  }
}

let pending = Promise.resolve();
const server = createServer((req, res) => {
  const processRequest = async () => {
    if (req.method === 'DELETE' && req.url === '/eval/session') {
      res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({ closing: true }));
      setImmediate(() => { void shutdown().catch(error => { console.error(error.message); process.exitCode = 1; }); });
      return;
    }
    const trace = { at: new Date().toISOString(), path: req.url, embedding_calls: 0, model_calls: [] };
    let status = 200, output;
    try {
      await checkOllama();
      if (req.method === 'GET' && req.url === '/eval/info') output = { ...info, ollama_available: ollamaAvailable };
      else {
        if (req.method !== 'POST' || !['/eval/search', '/eval/answer', '/eval/organize'].includes(req.url)) throw Object.assign(new Error('Unknown evaluation endpoint'), { status: 404 });
        if (values['search-only'] && req.url !== '/eval/search') throw Object.assign(new Error('Generation endpoints are disabled for this run'), { status: 405, code: 'GENERATION_DISABLED' });
        const chunks = []; let size = 0;
        for await (const chunk of req) { size += chunk.length; if (size > 16000) throw Object.assign(new Error('Request too large'), { status: 413 }); chunks.push(chunk); }
        const body = JSON.parse(Buffer.concat(chunks));
        const allowed = req.url === '/eval/organize' ? ['source_id'] : req.url === '/eval/search' ? ['question', 'mode'] : ['question', 'activity_id'];
        if (Object.keys(body).some(key => !allowed.includes(key))) throw Object.assign(new Error('Unexpected request fields; gold answers must not reach the system'), { status: 400 });
        if (req.url !== '/eval/organize' && (typeof body.question !== 'string' || !body.question.trim() || body.question.length > 500)) throw Object.assign(new Error('Question must be 1-500 characters'), { status: 400 });
        output = await store.run(() => req.url === '/eval/search' ? search(body, trace) : req.url === '/eval/answer' ? answer(body, trace) : organize(body, trace));
      }
    } catch (error) {
      status = error.status ?? 500;
      output = { error: { code: error.code ?? 'EVALUATION_REQUEST_FAILED', message: error.message, stack: error.stack } };
    }
    output.trace = trace;
    await appendFile(auditFile, JSON.stringify({ status, output }) + '\n');
    res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' }).end(JSON.stringify(output));
  };
  pending = pending.then(processRequest).catch(error => {
    if (!res.headersSent) res.writeHead(500, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ error: { code: 'ADAPTER_FAILURE', message: error.message } }));
  });
});

let stopping = false;
async function shutdown() {
  if (stopping) return;
  stopping = true;
  await new Promise(resolve => server.close(resolve));
  await pending;
  await store.close();
  const client = new pg.Client({ connectionString });
  await client.connect();
  try {
    await client.query('BEGIN');
    const vectors = await client.query("SELECT to_regclass('maple_notice_vectors') AS name");
    if (vectors.rows[0].name) await client.query('DELETE FROM maple_notice_vectors WHERE dataset=$1', [namespace]);
    await client.query('DELETE FROM maple_saved_files WHERE namespace=$1', [namespace]);
    await client.query('DELETE FROM maple_active_dataset WHERE namespace=$1', [namespace]);
    await client.query('COMMIT');
  } catch (error) { await client.query('ROLLBACK'); throw error; }
  finally { await client.end(); }
  await writeFile(join(directory, 'closed.json'), JSON.stringify({ namespace, cleaned: true, at: new Date().toISOString() }));
}
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => { void shutdown().catch(error => { console.error(error.message); process.exitCode = 1; }); });
server.listen(Number(values.port), '127.0.0.1', () => {
  console.log(JSON.stringify({ base_url: 'http://127.0.0.1:' + server.address().port, ...info }));
});
