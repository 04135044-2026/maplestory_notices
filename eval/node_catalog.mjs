// Transport-only reconstruction of site.mjs's private catalog-loading sequence.
// Parsing, merging, correction, evidence, ranking, and generation stay in legacy/src/.
import { catalogFromSnapshot } from '../legacy/src/catalog.mjs';
import { mergeManual, reviewDocument } from '../legacy/src/review.mjs';
import { splitEventPage, reconcileEventReview, savedEventTitle } from '../legacy/src/event-layout.mjs';
import { analyzedItems, primaryNotice } from '../legacy/src/notice-analysis.mjs';
import { withCorrections } from '../legacy/src/corrections.mjs';
import { imageKey } from '../legacy/src/images.mjs';
import { Problem } from '../legacy/src/notice.mjs';

export async function loadCatalog(store) {
  const json = async name => {
    try { return JSON.parse(await store.read(name, 'utf8')); }
    catch (error) { if (error.code === 'ENOENT') return null; throw error; }
  };
  const html = name => store.read(name, 'utf8');
  const registry = await json('discovery.json') ?? { entries: {} };
  const analysis = await json('notice-analysis.json') ?? {};
  const source = await json('activity-source.json') ?? await json('summary.json');
  let confirmed = [];
  const manual = await json('manual-split.json');
  if (source && manual && reviewDocument(await html(source.snapshot)).fingerprint === manual.fingerprint) {
    confirmed = manual.entries;
  }
  let primary = [];
  if (source) {
    try {
      primary = analyzedItems(primaryNotice, analysis[primaryNotice]) ??
        catalogFromSnapshot(await html(analysis[primaryNotice]?.fallbackSnapshot ?? source.snapshot));
    } catch (error) {
      if (!(error instanceof Problem)) throw error;
    }
  }
  const extra = (await Promise.all(Object.values(registry.entries).filter(entry => entry.kind === 'version').map(async original => {
    let entry = { ...original };
    if (entry.title === '新楓之谷') entry.title = savedEventTitle(await html(entry.snapshot)) || entry.title;
    const agent = entry.existing ? null : analyzedItems(entry.id, analysis[entry.id]);
    if (agent) return mergeManual(agent, entry.review?.entries ?? []);
    const fallback = analysis[entry.id]?.fallbackSnapshot;
    if (fallback && fallback !== entry.snapshot) entry = { ...entry, snapshot: fallback };
    const manual = entry.review?.snapshot === entry.snapshot ? entry.review.entries : [];
    const items = entry.existing ? mergeManual([], manual) : entry.review && entry.review.snapshot !== entry.snapshot ?
      mergeManual([], entry.review.entries) : reconcileEventReview(splitEventPage(await html(entry.snapshot), entry), manual);
    return items.map(item => ({ ...item, discoverySnapshot: entry.review?.snapshot ?? entry.snapshot }));
  }))).flat();
  const corrections = await json('source-corrections.json') ?? {};
  const related = new Map();
  for (const notice of Object.values(registry.entries).filter(entry => entry.kind !== 'version')) {
    for (const id of new Set(notice.matches.flatMap(block => block.activities.map(activity => activity.id)))) {
      if (!related.has(id)) related.set(id, []);
      related.get(id).push({ id: notice.id, title: notice.title });
    }
  }
  const items = [...mergeManual(primary, confirmed), ...extra].map(item => {
    const current = corrections[item.id]?.length ? withCorrections(item, corrections[item.id]) : item;
    return related.has(item.id) ? { ...current, relatedNotices: related.get(item.id) } : current;
  });
  return { items, images: await json('official-images.json') ?? {},
    preferences: await json('model-preferences.json') ?? {}, registry };
}

export function verifiedImageSources(item, records) {
  return [...new Set(item.images)].flatMap((url, index) => {
    const key = imageKey(url);
    const record = records[key];
    const note = record?.verifiedText?.[item.id];
    return note && note.version === record.version && (!item.announcement || note.snapshot === item.discoverySnapshot) ? [{
      id: key, scope: '官方圖片 ' + (index + 1) + ' · 已核對文字', text: note.text, methodId: note.methodId,
      image: '/images/' + key + '?v=' + encodeURIComponent(note.version),
    }] : [];
  });
}

export function serializeEntry(entry) {
  return { activity_id: entry.item.id, method_id: entry.method?.id ?? null,
    reward: entry.reward?.name ?? null, state: entry.state ?? null };
}

export const originalSourceId = Symbol('evaluation original source ID');

export function tagOriginalSources(item, imageSources) {
  const tag = source => ({ ...source, [originalSourceId]: source.id });
  return { item: { ...item, sources: item.sources.map(tag) }, imageSources: imageSources.map(tag) };
}

export function canonicalCitations(result, item, imageSources = []) {
  const allowed = new Set([...item.sources, ...imageSources].map(source => source.id));
  return result.facts.flatMap(fact => fact.sources.map(source => {
    const id = source[originalSourceId];
    if (!allowed.has(id)) throw new Error('Cannot map runtime citation to original evidence');
    return { runtime_id: source.id, activity_id: item.id, source_id: id,
      kind: source.image ? 'verified-image' : item.announcement ? 'model-written' : 'original-block' };
  }));
}
