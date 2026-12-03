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
  ocr?: OcrReadiness;
  extractors: { id: ExtractorName; available: boolean; ready?: boolean; status?: string; requiresOptIn: boolean }[];
  llmEnabled: boolean;
  mode: 'local' | 'demo';
  demoUploadsEnabled?: boolean;
  demoTtlSeconds?: number | null;
  demoSamples?: { id: string; locale: Locale }[];
  locales: Locale[];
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

export class RequestError extends Error {}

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
    throw new RequestError(typeof body?.detail === 'string' ? body.detail : 'generic');
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

export const writeHeaders = { 'X-Receipt-Client': '1' };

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
