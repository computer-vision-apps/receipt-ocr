import { useEffect, useRef, useState, type FormEvent } from 'react';
import { createRoot } from 'react-dom/client';
import { api, documents, endpoint, writeHeaders, type Capabilities, type ExtractorName, type Locale, type Receipt, type Summary, type Token } from './api';
import { message, t } from './content';
import { Preview } from './preview';
import { Review } from './review';
import './style.css';

const MAX_BYTES = 8 * 1024 * 1024;

function App() {
  const [history, setHistory] = useState<Summary[]>([]);
  const [receipt, setReceipt] = useState<Receipt>();
  const [active, setActive] = useState('');
  const [locale, setLocale] = useState<Locale>('en-US');
  const [extractor, setExtractor] = useState<ExtractorName>('deterministic');
  const [sampleId, setSampleId] = useState('cord-cafe-02');
  const [capabilities, setCapabilities] = useState<Capabilities>();
  const [file, setFile] = useState<File>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [announcement, setAnnouncement] = useState('');
  const [selected, setSelected] = useState<Token>();
  const [dirty, setDirty] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [reviewKey, setReviewKey] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const cameraInput = useRef<HTMLInputElement>(null);

  function updateSummary(item: Summary) {
    setHistory(previous => [item, ...previous.filter(other => other.documentId !== item.documentId)]);
  }

  useEffect(() => {
    const controller = new AbortController();
    api<{ documents: Summary[] }>(documents, { signal: controller.signal })
      .then(result => setHistory(result.documents))
      .catch(failure => { if (!controller.signal.aborted) setError(failure.message); });
    api<Capabilities>('/api/v1/capabilities', { signal: controller.signal })
      .then(result => setCapabilities(result))
      .catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let delay: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const item = await api<Receipt>(endpoint(active), { signal: controller.signal });
        if (controller.signal.aborted) return;
        setReceipt(item);
        updateSummary(item);
        if (item.status === 'processing') delay = setTimeout(poll, 650);
        else setAnnouncement(t(`status.${item.status}`));
      } catch (failure) {
        if (!controller.signal.aborted) setError((failure as Error).message);
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(delay); };
  }, [active, refresh]);

  function open(id: string) {
    setError('');
    setDirty(false);
    setSelected(undefined);
    setReceipt(undefined);
    if (id === active) setRefresh(value => value + 1);
    setActive(id);
  }

  async function importReceipt(preset?: { sampleId: string; locale: Locale }) {
    setError('');
    setAnnouncement('');
    setBusy(true);
    try {
      const format = preset ? preset.locale : locale;
      if (preset) setLocale(format);
      let result: { documentId: string };
      if (preset) {
        result = await api<{ documentId: string }>(
          `${documents}?sample=${encodeURIComponent(preset.sampleId)}&locale=${format}&extractor=${extractor}`,
          { method: 'POST', headers: writeHeaders },
        );
      } else {
        const body: Blob | undefined = file;
        if (!body || !body.size) throw new Error('empty_input');
        if (body.size > MAX_BYTES) throw new Error('upload_limit');
        result = await api<{ documentId: string }>(`${documents}?locale=${format}&extractor=${extractor}`, {
          method: 'POST', headers: { ...writeHeaders, 'Content-Type': 'application/octet-stream' }, body,
        });
      }
      open(result.documentId);
      setFile(undefined);
      if (fileInput.current) fileInput.current.value = '';
      if (cameraInput.current) cameraInput.current.value = '';
      heading.current?.focus();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function clearDemoSession() {
    setBusy(true);
    setError('');
    try {
      await api<void>('/api/v1/session', { method: 'DELETE', headers: writeHeaders });
      setHistory([]);
      open('');
      setAnnouncement(t('sessionCleared'));
      heading.current?.focus();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function remove(id: string) {
    setBusy(true);
    try {
      await api<void>(endpoint(id), { method: 'DELETE', headers: writeHeaders });
      setHistory(previous => previous.filter(item => item.documentId !== id));
      open('');
      setAnnouncement(t('deleted'));
      heading.current?.focus();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void importReceipt();
  }

  const demoMode = capabilities?.mode === 'demo';
  const uploadsEnabled = !demoMode || capabilities?.demoUploadsEnabled === true;
  const ocrReady = capabilities?.ocr ? capabilities.ocr.ready : true;
  const donutExt = capabilities?.extractors.find(e => e.id === 'donut');
  const donutNeedsWarmup = donutExt?.status === 'missing_weights' || donutExt?.status === 'corrupt_weights';
  const processing = !!active && (!receipt || receipt.status === 'processing') && !error;
  return <>
    <a className="skip" href="#workspace">{t('skip')}</a>
    <header className="brand-bar">
      <div className="frame brand-content">
        <span className="brand-mark" aria-hidden="true"><i></i><i></i><i></i></span>
        <span className="brand">{t('app')}</span>
        <span className="local"><span className={demoMode ? 'demo-dot' : ''} aria-hidden="true"></span>{t(demoMode ? 'demoBadge' : 'local')}</span>
      </div>
    </header>
    <main className="frame" id="workspace">
      <div className="intro">
        <h1 ref={heading} tabIndex={-1}>{t('workbench')}</h1>
        <p>{t('intro')}</p>
      </div>
      {!ocrReady && <section className="notice error demo-banner" role="alert">
        <strong>{t('ocrNotReadyTitle')}</strong>
        <p>{t('ocrNotReadyBody', { status: capabilities?.ocr?.status ?? 'missing_weights' })}</p>
      </section>}
      {demoMode && <section className="notice demo-banner" aria-label={t('demoBannerTitle')}>
        <div className="section-head">
          <div>
            <strong>{t('demoBannerTitle')}</strong>
            <p>{t('demoBannerBody', { minutes: Math.round((capabilities?.demoTtlSeconds ?? 1800) / 60) })}</p>
          </div>
          <button type="button" className="secondary" disabled={busy || processing} onClick={() => void clearDemoSession()}>
            {t('demoClear')}
          </button>
        </div>
      </section>}
      <div className="layout">
        <aside className="sidebar">
          <section className="surface intake" aria-labelledby="intake-title">
            <h2 id="intake-title">{t('source')}</h2>
            <form onSubmit={submit}>
              <fieldset disabled={busy || processing || dirty || !ocrReady}>
                {uploadsEnabled ? <>
                  <label htmlFor="receipt-file">{t('choose')}</label>
                  <input ref={fileInput} id="receipt-file" type="file" accept=".jpg,.jpeg,.png,.webp,.pdf"
                    aria-describedby="formats" onChange={event => setFile(event.target.files?.[0])} />
                  <input ref={cameraInput} id="receipt-camera" type="file" accept="image/*" capture="environment"
                    className="visually-hidden" aria-label={t('camera')}
                    onChange={event => setFile(event.target.files?.[0])} />
                  <button type="button" className="secondary" onClick={() => cameraInput.current?.click()}>{t('camera')}</button>
                  {file && <p className="helper">{t('selectedFile', { name: file.name })}</p>}
                  <p id="formats" className="helper">{t('formats')}</p>
                </> : <p className="helper">{t('demoSampleOnly')}</p>}
                <label htmlFor="locale">{t('locale')}</label>
                <select id="locale" value={locale} onChange={event => setLocale(event.target.value as Locale)}>
                  <option value="en-US">{t('localeUsd')}</option>
                  <option value="de-DE">{t('localeEur')}</option>
                  <option value="id-ID">{t('localeIdr')}</option>
                  <option value="ms-MY">{t('localeMyr')}</option>
                </select>
                <label htmlFor="extractor">{t('extractor')}</label>
                <select id="extractor" value={extractor} onChange={event => setExtractor(event.target.value as ExtractorName)}>
                  <option value="deterministic">{t('extractorDeterministic')}</option>
                  <option value="donut" disabled={donutExt ? !donutExt.available : false}>{t('extractorDonut')}</option>
                  <option value="llm" disabled={!capabilities?.llmEnabled}>{t('extractorLlm')}</option>
                </select>
                {donutNeedsWarmup && <p className="helper">{t('donutNeedsWarmup')}</p>}
                {uploadsEnabled && <button type="submit" className="primary" disabled={!file}>{t('import')}</button>}
                <button type="button" className="secondary" onClick={() => void importReceipt({ sampleId: 'synthetic', locale: 'en-US' })}>{t('sample')}</button>
                <div className="real-samples">
                  <label htmlFor="real-sample">{t('realSampleLabel')}</label>
                  <select id="real-sample" value={sampleId} onChange={event => setSampleId(event.target.value)}>
                    <option value="cord-bakery-01">{t('sampleBakery')}</option>
                    <option value="cord-cafe-02">{t('sampleCafe')}</option>
                    <option value="cord-mart-03">{t('sampleMart')}</option>
                    <option value="cord-crease-04">{t('sampleCrease')}</option>
                  </select>
                  <button type="button" className="secondary" onClick={() => void importReceipt({ sampleId, locale: 'id-ID' })}>
                    {t('realSampleButton')}
                  </button>
                  <p className="helper">{t('sampleAttribution')}</p>
                </div>
              </fieldset>
            </form>
            <p className="privacy">{t(demoMode ? 'privacyDemo' : 'privacy')}</p>
          </section>
          {!!history.length && <section className="surface history" aria-labelledby="history-title">
            <h2 id="history-title">{t('history')}</h2>
            <ul>{history.map(item => <li key={item.documentId}>
              <button type="button" disabled={busy || dirty || processing}
                aria-current={active === item.documentId ? 'true' : undefined}
                onClick={() => open(item.documentId)}>
                <strong>{item.merchant ?? t('unlabeled')}</strong><span>{t(`status.${item.status}`)}</span>
              </button>
            </li>)}</ul>
          </section>}
        </aside>
        <div className="main-column">
          <div role="status" className={announcement === t('saved') ? 'notice success' : 'visually-hidden'}>
            {announcement}
          </div>
          {error && <div role="alert" className="notice error">
            {message('error', error)}
            {active && !receipt && <button className="secondary" type="button" onClick={() => open(active)}>{t('reload')}</button>}
          </div>}
          {processing && <div className="surface state processing" role="status">
            <span className="scan-mark" aria-hidden="true"></span>
            <h2>{t('processingTitle')}</h2><p>{t('processingBody')}</p>
          </div>}
          {!active && <div className="surface state">
            <span className="scan-mark" aria-hidden="true"></span>
            <h2>{t('emptyTitle')}</h2><p>{t('emptyBody')}</p>
          </div>}
          {receipt?.status === 'failed' && <section className="surface failed">
            <h2>{t('failureTitle')}</h2><p role="alert">{message('error', receipt.errorCode)}</p>
            <button type="button" className="secondary" disabled={busy}
              onClick={() => void remove(receipt.documentId)}>{t('delete')}</button>
          </section>}
          {receipt?.proposal && <div className="review-layout">
            <Preview key={`${receipt.documentId}-${reviewKey}`} receipt={receipt}
              locked={busy || dirty} selected={selected} select={setSelected}
              reprocessed={item => {
                setReceipt(item); updateSummary(item); setDirty(false); setSelected(undefined);
                setReviewKey(v => v + 1); setAnnouncement(t('reprocessed'));
              }} />
            <Review key={`${receipt.documentId}-${receipt.version}-${refresh}-${reviewKey}`} receipt={receipt} locked={busy}
              select={setSelected} chosen={selected} dirtyChanged={setDirty} reload={() => open(active)}
              saved={item => {
                setReceipt(item); updateSummary(item); setDirty(false); setSelected(undefined); setAnnouncement(t('saved'));
                heading.current?.focus();
              }} remove={() => void remove(receipt.documentId)} />
          </div>}
        </div>
      </div>
    </main>
  </>;
}

document.title = t('app');
const root = document.getElementById('root');
if (root) createRoot(root).render(<App />);
