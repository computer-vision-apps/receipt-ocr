import { useEffect, useRef, useState } from 'react';
import { endpoint, type Page, type Receipt, type Token, type View } from './api';
import { t } from './content';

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

function paint(ctx: CanvasRenderingContext2D, image: HTMLImageElement, page: Page, view: View, token?: Token) {
  ctx.drawImage(image, 0, 0);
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
  selected: Token | undefined;
  select: (token?: Token) => void;
}

export function Preview({ receipt, selected, select }: Props) {
  const [view, setView] = useState<View>('corrected');
  const [choice, setChoice] = useState(0);
  const pageIndex = selected?.page ?? choice;
  const page = receipt.pages?.[pageIndex];
  const [failed, setFailed] = useState(false);
  const showImage = receipt.previewAvailable && !!page;
  const canvas = useRef<HTMLCanvasElement>(null);
  const size = view === 'original' ? page?.originalSize : page?.ocrSize;

  useEffect(() => {
    if (!page || !showImage) return;
    const image = new Image();
    image.onload = () => {
      setFailed(false);
      const ctx = canvas.current?.getContext('2d');
      if (ctx) paint(ctx, image, page, view, selected);
    };
    image.onerror = () => setFailed(true);
    image.src = `${endpoint(receipt.documentId)}/pages/${pageIndex}/${view}`;
    return () => { image.onload = null; image.onerror = null; };
  }, [page, pageIndex, receipt.documentId, selected, showImage, view]);

  const tokens = receipt.tokens?.filter(token => token.page === pageIndex) ?? [];
  return <section className="surface evidence" aria-labelledby="preview-title">
    <header className="section-head">
      <h2 id="preview-title">{t('preview')}</h2>
      <div className="segmented">
        {(['original', 'corrected'] as const).map(option =>
          <button type="button" key={option} aria-pressed={view === option} onClick={() => setView(option)}>
            {t(option)}
          </button>)}
      </div>
    </header>
    {(receipt.pages?.length ?? 0) > 1 && <label className="page-select">{t('pages')}
      <select value={pageIndex} onChange={event => { setChoice(Number(event.target.value)); select(); }}>
        {receipt.pages?.map((_, index) => <option key={index} value={index}>{t('page', { number: index + 1 })}</option>)}
      </select>
    </label>}
    <div className="preview-stage">
      {showImage && <canvas ref={canvas} width={size?.[0]} height={size?.[1]} hidden={failed} role="img"
        aria-label={t('previewAlt', { view: t(view), number: pageIndex + 1 })} />}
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
