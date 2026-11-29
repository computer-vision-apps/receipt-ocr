import model from '../public/receipt-ocr.model.json';

const content = model.locales.en;
export type Key = keyof typeof content;

export function t(key: Key, values: Record<string, string | number> = {}) {
  return content[key].replace(/\{(\w+)\}/g, (_, name: string) => String(values[name] ?? ''));
}

export function message(namespace: 'error' | 'warning', code: string | null) {
  const key = `${namespace}.${code}`;
  return Object.hasOwn(content, key) ? t(key as Key) : t('error.generic');
}
