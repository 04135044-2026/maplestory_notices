import { fingerprint } from '../legacy/src/incremental.mjs';
import { methodContext } from '../legacy/src/catalog.mjs';
import { searchCatalog } from '../legacy/src/search.mjs';
import { rewardAvailability } from '../legacy/src/periods.mjs';

// Match semanticDocuments's representation and keys, omitting only its two filters.
export function allActivityDocuments(items, now, images) {
  return searchCatalog(items, { query: '' }, now, images, { includeMethods: true })
    .map(entry => ({ ...entry, availability: entry.reward ? rewardAvailability(entry.periods, now) : null }))
    .map(entry => {
      const { item, method, reward } = entry;
      const details = method ? methodContext(item, method).map(source => source.text).join('\n') : '';
      const text = [item.title, method?.title, reward?.name, reward?.category, reward?.condition,
        details.slice(0, 900)].filter(Boolean).join('\n');
      const key = fingerprint([item.id, method?.id, reward?.name, reward?.group, text]);
      return { key, text, entry };
    });
}

export function candidateCoverage(documents) {
  return {
    documents: documents.length,
    unique_documents: new Set(documents.map(document => document.key)).size,
    activity_ids: [...new Set(documents.map(document => document.entry.item.id))].sort(),
    method_ids: [...new Set(documents.flatMap(document => document.entry.method ? [document.entry.method.id] : []))].sort(),
  };
}
