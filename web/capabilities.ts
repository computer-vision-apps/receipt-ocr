import { useEffect, useState } from 'react';
import { api, loadCapabilities, writeHeaders, type Capabilities } from './api';

const FRESH_MS = 60_000;
type Settings =
  | { state: 'loading' | 'unavailable' }
  | { state: 'verified'; capabilities: Capabilities; expires: number };

const loading: Settings = { state: 'loading' };

export function useCapabilities() {
  const [settings, setSettings] = useState<Settings>(loading);
  const [request, setRequest] = useState({ warmup: false });

  function retry(warmup = false) {
    setSettings(loading);
    setRequest({ warmup });
  }

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;

    async function refresh(warmup = false) {
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(6000)]);
      try {
        if (warmup) await api('/api/v1/ocr/warmup', { method: 'POST', headers: writeHeaders, signal });
        const capabilities = await loadCapabilities(signal);
        if (controller.signal.aborted) return;
        const expires = Date.now() + FRESH_MS;
        setSettings({ state: 'verified', capabilities, expires });
        const warming = capabilities.ocr.status === 'warming_up';
        timer = setTimeout(() => {
          if (!warming) setSettings(loading);
          void refresh();
        }, warming ? 1000 : FRESH_MS);
      } catch {
        if (!controller.signal.aborted) setSettings({ state: 'unavailable' });
      }
    }

    void refresh(request.warmup);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [request]);

  function current() {
    if (settings.state !== 'verified') return undefined;
    if (Date.now() >= settings.expires) {
      retry();
      return undefined;
    }
    return settings.capabilities;
  }

  return { settings, current, retry };
}
