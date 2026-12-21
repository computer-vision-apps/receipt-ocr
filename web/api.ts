export type Locale = 'en-US' | 'de-DE' | 'id-ID' | 'ms-MY';
export type Currency = 'USD' | 'EUR' | 'IDR' | 'MYR';
export type ExtractorName = 'deterministic' | 'donut' | 'llm';
export type Status = 'processing' | 'needs_review' | 'confirmed' | 'failed';
export type Box = [number, number, number, number];
export type View = 'original' | 'corrected';

export interface OcrReadiness {
  ready: boolean;
  status: string;
  engine?: string;
  version?: string;
}

export interface Capabilities {
  ocr: OcrReadiness;
  extractors: { id: ExtractorName; available: boolean; ready?: boolean; status?: string; requiresOptIn: boolean }[];
  llmEnabled: boolean;
  mode: 'local' | 'demo';
  demoUploadsEnabled: boolean;
  demoTtlSeconds: number | null;
}

export interface Token {
  id: string;
  page: number;
  text: string;
  box: Box;
  confidence: number;
}

export interface Evidence {
  text: string;
  tokenIds: string[];
  confidence: number;
  unsupported?: boolean;
}

export interface Values {
  merchant: string | null;
  date: string | null;
  tax: number | null;
  discount: number | null;
  total: number | null;
  items: { name: string; amount: number }[];
}
export type Field = 'merchant' | 'date' | 'tax' | 'discount' | 'total';

export interface Summary {
  documentId: string;
  status: Status;
  locale: Locale;
  currency: Currency;
  merchant: string | null;
  version: number;
  createdAt: string;
  retentionExpiresAt: string;
  errorCode: string | null;
}

export type Corner = [number, number];

export interface Page {
  originalSize: [number, number];
  ocrSize: [number, number];
  originalToOcr: number[][];
  geometry?: {
    quadDetected?: boolean;
    quadSource?: string;
    quad?: Corner[] | null;
    deskewDegrees?: number;
  };
}

export interface Receipt extends Summary {
  previewAvailable: boolean;
  pages?: Page[];
  tokens?: Token[];
  proposal?: {
    values: Values;
    sources: Record<Field, Evidence | null> & { items: { name: Evidence; amount: Evidence }[] };
    warnings: string[];
    differenceMinor: number | null;
    extractor?: { name: string; version: string };
  };
  review?: { values: Values; differenceMinor: number | null; acceptedDiscrepancy: boolean };
}

export class RequestError extends Error {
  constructor(code: string, readonly status?: number) {
    super(code);
  }
}

export const documents = '/api/v1/documents';
export const endpoint = (id: string) => `${documents}/${encodeURIComponent(id)}`;

export async function api<T>(url: string, options: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, options);
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error;
    throw new RequestError('network');
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new RequestError(typeof body?.detail === 'string' ? body.detail : 'generic', response.status);
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

export const writeHeaders = { 'X-Receipt-Client': '1' };

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

const OCR_STATUSES = new Set([
  'ready', 'missing_weights', 'corrupt_weights', 'runtime_unavailable', 'unknown_model',
  'warmup_required', 'warming_up', 'warmup_failed', 'warmup_timeout',
]);

function isCapabilities(value: unknown): value is Capabilities {
  if (!record(value) || (value.mode !== 'local' && value.mode !== 'demo')) return false;
  if (typeof value.demoUploadsEnabled !== 'boolean' || typeof value.llmEnabled !== 'boolean') return false;
  const ttl = value.demoTtlSeconds;
  if (value.mode === 'demo' ? typeof ttl !== 'number' || !Number.isInteger(ttl) || ttl < 60 || ttl > 1800
    : ttl !== null) return false;
  if (!record(value.ocr) || typeof value.ocr.ready !== 'boolean' || typeof value.ocr.status !== 'string'
    || !OCR_STATUSES.has(value.ocr.status)
    || value.ocr.ready !== (value.ocr.status === 'ready')) return false;
  return Array.isArray(value.extractors) && value.extractors.every((item: unknown) =>
    record(item) && (item.id === 'deterministic' || item.id === 'donut' || item.id === 'llm')
    && typeof item.available === 'boolean' && typeof item.requiresOptIn === 'boolean'
    && (item.status === undefined || typeof item.status === 'string'));
}

export async function loadCapabilities(signal = AbortSignal.timeout(6000)): Promise<Capabilities> {
  const response = await api<unknown>('/api/v1/capabilities', { signal, cache: 'no-store' });
  if (!isCapabilities(response)) throw new RequestError('capabilities_unavailable');
  return response;
}

export function amount(value: number | null, locale: Locale) {
  if (value === null) return '';
  if (locale === 'id-ID') return String(value);
  const sign = value < 0 ? '-' : '';
  const magnitude = Math.abs(value);
  const whole = Math.floor(magnitude / 100);
  const frac = String(magnitude % 100).padStart(2, '0');
  const sep = locale === 'de-DE' ? ',' : '.';
  return `${sign}${whole}${sep}${frac}`;
}
