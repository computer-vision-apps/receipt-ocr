import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import { api, endpoint, writeHeaders, type Corner, type Page, type Receipt, type Token, type View } from './api';
import { message, t } from './content';

const CORNER_KEYS = ['topLeft', 'topRight', 'bottomRight', 'bottomLeft'] as const;

function project(point: number[], page: Page, view: View) {
  if (view === 'corrected') return point;
  const [[a, b, c], [d, e, f], [g, h, i]] = page.originalToOcr;
  const [x, y] = point;
  const u = a - x * g, v = b - x * h;
  const w = d - y * g, z = e - y * h;
  const det = u * z - v * w;
  if (Math.abs(det) < 1e-8) return point;
  return [((x * i - c) * z - v * (y * i - f)) / det,
    (u * (y * i - f) - (x * i - c) * w) / det];
}

function defaultCorners(page: Page): Corner[] {
  const quad = page.geometry?.quad;
  if (quad && quad.length === 4) return quad.map(([x, y]) => [x, y]);
  const [w, h] = page.originalSize;
  return [
    [Math.round(w * 0.08), Math.round(h * 0.08)],
    [Math.round(w * 0.92), Math.round(h * 0.08)],
    [Math.round(w * 0.92), Math.round(h * 0.92)],
    [Math.round(w * 0.08), Math.round(h * 0.92)],
  ];
}

function paint(
  ctx: CanvasRenderingContext2D,
  image: HTMLImageElement,
  page: Page,
  view: View,
  editing: boolean,
  token?: Token,
) {
  ctx.drawImage(image, 0, 0);
  if (view === 'original' && !editing && page.geometry?.quad?.length === 4) {
    ctx.save();
    ctx.beginPath();
    page.geometry.quad.forEach(([qx, qy], idx) => {
      if (idx === 0) ctx.moveTo(qx, qy);
      else ctx.lineTo(qx, qy);
    });
    ctx.closePath();
    ctx.setLineDash([8, 6]);
    ctx.strokeStyle = 'rgba(73, 49, 170, 0.85)';
    ctx.lineWidth = Math.max(2, image.width / 220);
    ctx.stroke();
    ctx.restore();
  }
  if (!token) return;
  const [x, y, width, height] = token.box;
  const corners = [[x, y], [x + width, y], [x + width, y + height], [x, y + height]];
  ctx.beginPath();
  corners.forEach((corner, index) => {
    const [px, py] = project(corner, page, view);
    if (index === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  });
  ctx.closePath();
  ctx.fillStyle = 'rgba(88, 68, 179, 0.18)';
  ctx.fill();
  ctx.strokeStyle = '#4931aa';
  ctx.lineWidth = Math.max(2, image.width / 250);
  ctx.stroke();
}

interface Props {
  receipt: Receipt;
  locked: boolean;
  selected: Token | undefined;
  select: (token?: Token) => void;
  reprocessed: (receipt: Receipt) => void;
}

export function Preview({ receipt, locked, selected, select, reprocessed }: Props) {
  const [view, setView] = useState<View>('corrected');
  const [choice, setChoice] = useState(0);
  const pageIndex = selected?.page ?? choice;
  const page = receipt.pages?.[pageIndex];
  const [failed, setFailed] = useState(false);
  const [editing, setEditing] = useState(false);
  const [corners, setCorners] = useState<Corner[]>(() => (page ? defaultCorners(page) : []));
  const [dragging, setDragging] = useState<number | null>(null);
  const [applying, setApplying] = useState(false);
  const [cornerError, setCornerError] = useState('');
  const showImage = receipt.previewAvailable && !!page;
  const canvas = useRef<HTMLCanvasElement>(null);
  const frameRef = useRef<HTMLDivElement>(null);
  const size = view === 'original' ? page?.originalSize : page?.ocrSize;

  useEffect(() => {
    if (!page || !showImage) return;
    const image = new Image();
    image.onload = () => {
      setFailed(false);
      const ctx = canvas.current?.getContext('2d');
      if (ctx) paint(ctx, image, page, view, editing, selected);
    };
    image.onerror = () => setFailed(true);
    image.src = `${endpoint(receipt.documentId)}/pages/${pageIndex}/${view}?v=${receipt.tokens?.length ?? 0}`;
    return () => { image.onload = null; image.onerror = null; };
  }, [editing, page, pageIndex, receipt.documentId, receipt.tokens?.length, selected, showImage, view]);

  function startEditing() {
    if (!page) return;
    setCornerError('');
    setCorners(defaultCorners(page));
    setView('original');
    setEditing(true);
  }

  function updateCorner(idx: number, x: number, y: number) {
    if (!page) return;
    const [origW, origH] = page.originalSize;
    const clampedX = Math.max(0, Math.min(origW - 1, Math.round(x)));
    const clampedY = Math.max(0, Math.min(origH - 1, Math.round(y)));
    setCorners(prev => prev.map((pt, i) => (i === idx ? [clampedX, clampedY] : pt)));
  }

  function pointerMove(event: PointerEvent<HTMLButtonElement>, idx: number) {
    if (dragging !== idx || !frameRef.current || !page) return;
    const rect = frameRef.current.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const [origW, origH] = page.originalSize;
    const x = ((event.clientX - rect.left) / rect.width) * origW;
    const y = ((event.clientY - rect.top) / rect.height) * origH;
    updateCorner(idx, x, y);
  }

  function keyMove(event: KeyboardEvent<HTMLButtonElement>, idx: number) {
    const step = event.shiftKey ? 30 : 8;
    const [cx, cy] = corners[idx];
    if (event.key === 'ArrowLeft') { event.preventDefault(); updateCorner(idx, cx - step, cy); }
    else if (event.key === 'ArrowRight') { event.preventDefault(); updateCorner(idx, cx + step, cy); }
    else if (event.key === 'ArrowUp') { event.preventDefault(); updateCorner(idx, cx, cy - step); }
    else if (event.key === 'ArrowDown') { event.preventDefault(); updateCorner(idx, cx, cy + step); }
  }

  async function applyCorners() {
    setCornerError('');
    setApplying(true);
    try {
      const updated = await api<Receipt>(`${endpoint(receipt.documentId)}/corners`, {
        method: 'POST',
        headers: { ...writeHeaders, 'Content-Type': 'application/json' },
        body: JSON.stringify({ corners }),
      });
      setEditing(false);
      setView('corrected');
      reprocessed(updated);
    } catch (failure) {
      setCornerError((failure as Error).message);
    } finally {
      setApplying(false);
    }
  }

  const tokens = receipt.tokens?.filter(token => token.page === pageIndex) ?? [];
  const origW = page?.originalSize[0] ?? 1;
  const origH = page?.originalSize[1] ?? 1;

  return <section className="surface evidence" aria-labelledby="preview-title">
    <header className="section-head">
      <h2 id="preview-title">{t('preview')}</h2>
      <div className="actions">
        {showImage && pageIndex === 0 && !editing && <button type="button" className="quiet" disabled={locked || applying}
          onClick={startEditing}>{t('adjustCorners')}</button>}
        <div className="segmented">
          {(['original', 'corrected'] as const).map(option =>
            <button type="button" key={option} aria-pressed={view === option} disabled={editing}
              onClick={() => setView(option)}>{t(option)}</button>)}
        </div>
      </div>
    </header>
    {editing && <div className="corner-bar">
      <p className="helper">{t('cornerHelp')}</p>
      <div className="actions">
        <button type="button" className="primary" disabled={applying} onClick={() => void applyCorners()}>
          {t(applying ? 'applyingCorners' : 'applyCorners')}
        </button>
        <button type="button" className="secondary" disabled={applying} onClick={() => setEditing(false)}>
          {t('cancel')}
        </button>
      </div>
      {cornerError && <p className="notice error" role="alert">{message('error', cornerError)}</p>}
    </div>}
    {(receipt.pages?.length ?? 0) > 1 && !editing && <label className="page-select">{t('pages')}
      <select value={pageIndex} onChange={event => { setChoice(Number(event.target.value)); select(); }}>
        {receipt.pages?.map((_, index) => <option key={index} value={index}>{t('page', { number: index + 1 })}</option>)}
      </select>
    </label>}
    <div className="preview-stage">
      {showImage && <div className="canvas-frame" ref={frameRef}>
        <canvas ref={canvas} width={size?.[0]} height={size?.[1]} hidden={failed} role="img"
          aria-label={t('previewAlt', { view: t(view), number: pageIndex + 1 })} />
        {editing && view === 'original' && !failed && corners.length === 4 && <>
          <svg className="quad-overlay" viewBox={`0 0 ${origW} ${origH}`} aria-hidden="true">
            <polygon points={corners.map(([x, y]) => `${x},${y}`).join(' ')} />
          </svg>
          {corners.map(([cx, cy], idx) => <button key={CORNER_KEYS[idx]} type="button" className="corner-handle"
            aria-label={t('cornerHandle', { name: t(`corner.${CORNER_KEYS[idx]}`), x: Math.round(cx), y: Math.round(cy) })}
            style={{ left: `${(cx / origW) * 100}%`, top: `${(cy / origH) * 100}%` }}
            onPointerDown={e => { setDragging(idx); e.currentTarget.setPointerCapture(e.pointerId); }}
            onPointerMove={e => pointerMove(e, idx)}
            onPointerUp={() => setDragging(null)}
            onPointerCancel={() => setDragging(null)}
            onKeyDown={e => keyMove(e, idx)} />)}
        </>}
      </div>}
      {(!showImage || failed) && <p>{t('previewGone')}</p>}
    </div>
    <details className="tokens">
      <summary>{t('tokens')}</summary>
      {tokens.length ? <ul>{tokens.map(token => <li key={token.id}>
        <button type="button" aria-pressed={selected?.id === token.id} onClick={() => select(token)}>
          {t('tokenPosition', { text: token.text, confidence: token.confidence, box: token.box.join(', ') })}
        </button>
      </li>)}</ul> : <p>{t('noTokens')}</p>}
    </details>
  </section>;
}
