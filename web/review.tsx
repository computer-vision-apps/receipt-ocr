import { useRef, useState, type FormEvent } from 'react';
import { amount, api, endpoint, writeHeaders, type Evidence, type Field, type Receipt, type Token } from './api';
import { message, t } from './content';

const fields: Field[] = ['merchant', 'date', 'tax', 'discount', 'total'];
interface Item {
  id: number;
  name: string;
  amount: string;
}

interface Props {
  receipt: Receipt;
  locked: boolean;
  select: (token?: Token) => void;
  chosen: Token | undefined;
  saved: (receipt: Receipt) => void;
  reload: () => void;
  remove: () => void;
  dirtyChanged: (dirty: boolean) => void;
}

function Source({ source, selected, choose }: {
  source?: Evidence | null; selected: boolean; choose: (id: string) => void;
}) {
  if (!source) return <span className="no-source">{t('noEvidence')}</span>;
  if (source.unsupported) {
    return <span className="source-unsupported">{t('unsupportedSource', { text: source.text })}</span>;
  }
  return <button type="button" className="source" aria-pressed={selected}
    onClick={() => choose(source.tokenIds.at(-1) ?? '')}>
    {t('sourceEvidence', { text: source.text, confidence: source.confidence })}
  </button>;
}

export function Review({ receipt, locked, select, chosen, saved, reload, remove, dirtyChanged }: Props) {
  const proposal = receipt.proposal;
  const values = receipt.review?.values ?? proposal?.values;
  const [entries, setEntries] = useState({
    merchant: values?.merchant ?? '', date: values?.date ?? '', tax: amount(values?.tax ?? null, receipt.locale),
    discount: amount(values?.discount ?? null, receipt.locale), total: amount(values?.total ?? null, receipt.locale),
  });
  const [items, setItems] = useState<Item[]>(() => (values?.items ?? []).map((item, index) =>
    ({ ...item, amount: amount(item.amount, receipt.locale), id: index })));
  const nextId = useRef(items.length);
  const [confirmed, setConfirmed] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [deletePrompt, showDelete] = useState(false);
  const errorBox = useRef<HTMLDivElement>(null);
  const deleteButton = useRef<HTMLButtonElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);

  function edited() {
    setDirty(true);
    dirtyChanged(true);
    setConfirmed(false);
    setAccepted(false);
  }

  function choose(id: string) {
    select(receipt.tokens?.find(token => token.id === id));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError('');
    setBusy(true);
    try {
      const updated = await api<Receipt>(`${endpoint(receipt.documentId)}/review`, {
        method: 'PATCH', headers: { ...writeHeaders, 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...entries, date: entries.date || null,
          items: items.map(({ name, amount }) => ({ name, amount })),
          version: receipt.version, confirmed, acceptDiscrepancy: accepted }),
      });
      saved(updated);
    } catch (failure) {
      setError((failure as Error).message);
      requestAnimationFrame(() => errorBox.current?.focus());
    } finally {
      setBusy(false);
    }
  }

  const canExport = receipt.status === 'confirmed' && !dirty;
  const remainingWarnings = proposal?.warnings.filter(code => code !== 'total_discrepancy') ?? [];
  const discrepancy = proposal?.differenceMinor;
  const evidence = (source: Evidence | null | undefined) =>
    <Source source={source} selected={!!chosen && source?.tokenIds.includes(chosen.id) === true} choose={choose} />;

  return <section className="surface review" aria-labelledby="review-title">
    <header className="section-head">
      <h2 id="review-title">{t('review')}</h2>
      <div className="actions">
        {proposal?.extractor?.name && <span className="version">{t('extractedBy', { extractor: proposal.extractor.name })}</span>}
        {receipt.version > 0 && <span className="version">{t('reviewedVersion', { version: receipt.version })}</span>}
      </div>
    </header>
    <p className="helper">{t('reviewHelp')}</p>
    {!!discrepancy && <div className="notice" role="note">
      <strong>{t('warningTitle')}</strong>
      <p>{t(receipt.review && !dirty ? 'originalDiscrepancy' : 'discrepancy', { amount: `${amount(Math.abs(discrepancy), receipt.locale)} ${receipt.currency}` })}</p>
    </div>}
    {!!receipt.review?.differenceMinor && <p className="notice">{t('reviewDelta', {
      amount: `${amount(receipt.review.differenceMinor, receipt.locale)} ${receipt.currency}`,
    })}</p>}
    {!!remainingWarnings.length && <ul className="warning-list">
      {remainingWarnings.map(code => <li key={code}>{message('warning', code)}</li>)}
    </ul>}
    <form onSubmit={submit}>
      <fieldset disabled={busy || locked || deletePrompt} className="edit-area">
        <div className="fields">
          {fields.map(field => <div key={field} className={`field field-${field}`}>
            <label htmlFor={field}>{t(field)}</label>
            <input id={field} value={entries[field]} type={field === 'date' ? 'date' : 'text'}
              inputMode={['tax', 'discount', 'total'].includes(field) ? 'decimal' : undefined}
              maxLength={field === 'merchant' ? 100 : 24} required={field === 'merchant' || field === 'total'}
              onChange={event => { setEntries({ ...entries, [field]: event.target.value }); edited(); }} />
            {evidence(proposal?.sources[field])}
          </div>)}
        </div>
        <fieldset className="line-items">
          <legend>{t('items')}</legend>
          {items.map((item, index) => {
            const source = receipt.review ? undefined : proposal?.sources.items[item.id];
            const update = (change: Partial<Item>) => {
              setItems(rows => rows.map(row => row.id === item.id ? { ...row, ...change } : row));
              edited();
            };
            return <div className="item-row" key={item.id}>
              <div className="field">
                <label htmlFor={`item-${item.id}`}>{t('itemName', { number: index + 1 })}</label>
                <input id={`item-${item.id}`} required maxLength={100} value={item.name}
                  onChange={event => update({ name: event.target.value })} />
                {!receipt.review && evidence(source?.name)}
              </div>
              <div className="field">
                <label htmlFor={`amount-${item.id}`}>{t('itemAmount', { number: index + 1 })}</label>
                <input id={`amount-${item.id}`} required maxLength={24} inputMode="decimal" value={item.amount}
                  onChange={event => update({ amount: event.target.value })} />
                {!receipt.review && evidence(source?.amount)}
              </div>
              <button type="button" className="remove" aria-label={t('removeItem', { number: index + 1 })}
                onClick={() => { setItems(items.filter(row => row.id !== item.id)); edited(); }}>×</button>
            </div>;
          })}
          <button type="button" className="secondary" disabled={items.length >= 60} onClick={() => {
            const id = nextId.current++;
            setItems(rows => [...rows, { id, name: '', amount: '' }]); edited();
          }}>{t('addItem')}</button>
        </fieldset>
        {receipt.review && !!proposal?.sources.items.length && <details className="tokens"><summary>{t("originalItems")}</summary>{proposal.sources.items.map((item, index) => <div className="actions" key={index}>{evidence(item.name)}{evidence(item.amount)}</div>)}</details>}
        <div className="confirmation">
          <label className="check"><input type="checkbox" checked={confirmed}
            onChange={event => setConfirmed(event.target.checked)} />{t('confirm')}</label>
          {((!!discrepancy && !receipt.review) || error === 'discrepancy_confirmation_required') &&
            <label className="check"><input type="checkbox" checked={accepted}
              onChange={event => setAccepted(event.target.checked)} />{t('acceptDelta')}</label>}
          {dirty && <button type="button" className="secondary" onClick={reload}>{t("discard")}</button>}
          <button type="submit" className="primary" disabled={!confirmed}>{t(busy ? 'saving' : 'save')}</button>
        </div>
      </fieldset>
      {!!error && <div className="notice error" role="alert" ref={errorBox} tabIndex={-1}>
        {message('error', error)}
        {error === 'version_conflict' && <button className="secondary" type="button" onClick={reload}>{t('reload')}</button>}
      </div>}
    </form>
    <div className="export">
      <h3>{t('export')}</h3>
      {canExport ? <div className="actions">
        <a className="secondary" href={`${endpoint(receipt.documentId)}/export?format=json`}>{t('json')}</a>
        <a className="secondary" href={`${endpoint(receipt.documentId)}/export?format=csv`}>{t('csv')}</a>
      </div> : <p className="helper">{t('exportLocked')}</p>}
    </div>
    {deletePrompt ? <div className="notice danger">
      <p>{t('deletePrompt')}</p>
      <div className="actions">
        <button ref={cancelButton} type="button" className="secondary" disabled={locked} onClick={() => {
          showDelete(false); requestAnimationFrame(() => deleteButton.current?.focus());
        }}>{t('cancel')}</button>
        <button type="button" className="danger-button" disabled={locked} onClick={remove}>{t('deleteConfirm')}</button>
      </div>
    </div> : <button ref={deleteButton} type="button" className="quiet danger-text" disabled={busy || locked}
      onClick={() => { showDelete(true); requestAnimationFrame(() => cancelButton.current?.focus()); }}>
      {t('delete')}
    </button>}
  </section>;
}
