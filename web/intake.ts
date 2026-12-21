import { api, documents, RequestError, writeHeaders, type Capabilities, type ExtractorName, type Locale } from './api';

const storageKey = 'receipt-desk.pending-import';
const operationId = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const locales = ['en-US', 'de-DE', 'id-ID', 'ms-MY'];
const extractors = ['deterministic', 'donut', 'llm'];
const samples = ['synthetic', 'cord-bakery-01', 'cord-cafe-02', 'cord-mart-03', 'cord-crease-04'];

export type PendingImport = {
  id: string;
  mode: Capabilities['mode'];
  locale: Locale;
  extractor: ExtractorName;
  expiresAt: number;
  sample?: string;
};

export function readPendingImport(): PendingImport | undefined {
  try {
    const value: PendingImport | null = JSON.parse(sessionStorage.getItem(storageKey) ?? 'null');
    if (value && typeof value.id === 'string' && operationId.test(value.id)
      && (value.mode === 'local' || value.mode === 'demo')
      && locales.includes(value.locale) && extractors.includes(value.extractor)
      && (value.sample === undefined || samples.includes(value.sample))
      && typeof value.expiresAt === 'number' && value.expiresAt > Date.now()) return value;
  } catch {
    // Storage can be unavailable in restricted browser contexts.
  }
}

export function savePendingImport(pending?: PendingImport) {
  try {
    if (pending) sessionStorage.setItem(storageKey, JSON.stringify(pending));
    else sessionStorage.removeItem(storageKey);
  } catch {
    // The current tab can still retry from its in-memory state.
  }
}

export async function recoverImport(pending: PendingImport) {
  try {
    return await api<{ documentId: string }>(`/api/v1/imports/${pending.id}`, {
      signal: AbortSignal.timeout(6000),
    });
  } catch (failure) {
    if (failure instanceof RequestError && failure.status === 404) return undefined;
    throw failure;
  }
}

export function sendImport(pending: PendingImport, body?: File) {
  const query = new URLSearchParams({ locale: pending.locale, extractor: pending.extractor });
  if (pending.sample) query.set('sample', pending.sample);
  return api<{ documentId: string }>(`${documents}?${query}`, {
    method: 'POST',
    headers: { ...writeHeaders, 'Idempotency-Key': pending.id, 'Content-Type': 'application/octet-stream' },
    body,
    signal: AbortSignal.timeout(20_000),
  });
}
