import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdir, mkdtemp, readFile } from 'node:fs/promises';
import net from 'node:net';
import { join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import AxeBuilder from '@axe-core/playwright';
import { chromium } from 'playwright';

const folder = resolve('.local/browser-test');
const artifacts = resolve('.local/browser-evidence');
await mkdir(folder, { recursive: true });
await mkdir(artifacts, { recursive: true });
const listener = net.createServer().listen(0, '127.0.0.1');
await once(listener, 'listening');
const { port } = listener.address();
await new Promise(resolveClose => listener.close(resolveClose));
const url = `http://127.0.0.1:${port}`;
const profile = await mkdtemp(join(folder, 'run-'));
const defaultPython = resolve(process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python');
const python = process.env.RECEIPT_PYTHON || defaultPython;
const parent = spawn(python, [
  '-m', 'uvicorn', 'tests.browser_server:app', '--host', '127.0.0.1',
  '--port', String(port), '--no-access-log', '--no-proxy-headers',
], { stdio: 'inherit', windowsHide: true,
  env: { ...process.env, RECEIPT_BROWSER_PROFILE: profile, PYTHONPATH: resolve('.') },
});
const exited = once(parent, 'exit');
const documents = '/api/v1/documents';
const writeHeaders = { 'X-Receipt-Client': '1' };
let browser;

async function ready() {
  const deadline = Date.now() + 75000;
  while (Date.now() < deadline && parent.exitCode === null) {
    const response = await fetch(url + '/health/ready').catch(() => null);
    if (response?.ok) return;
    await delay(150);
  }
  throw new Error('Isolated app did not become ready');
}

async function axe(page) {
  const report = await new AxeBuilder({ page }).withTags([
    'wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa',
  ]).analyze();
  assert.deepEqual(report.violations.map(item => [item.id, item.nodes.map(node => node.target)]), []);
}

async function phoneSample(browser) {
  const context = await browser.newContext({ viewport: { width: 360, height: 740 } });
  const page = await context.newPage();
  const onScreen = locator => locator.evaluate(node => {
    const { top } = node.getBoundingClientRect();
    return top >= 0 && top < document.documentElement.clientHeight;
  });
  try {
    await page.goto(url);
    await page.getByRole('button', { name: 'Try a synthetic receipt' }).click();
    const evidence = page.getByRole('heading', { name: 'Receipt evidence' });
    await evidence.waitFor();
    assert.equal(await onScreen(evidence), true, 'A phone user must see the receipt they just asked for');
    await page.evaluate(() => { document.documentElement.scrollTop = 0; });
    await page.locator('.history button').click();
    await evidence.waitFor();
    assert.equal(await onScreen(evidence), true, 'Opening a recent receipt must bring it into view');
    const { documents: items } = await (await context.request.get(url + documents)).json();
    for (const { documentId } of items) {
      await context.request.delete(url + documents + '/' + documentId, { headers: writeHeaders });
    }
    console.log('Phone: the sample and a reopened receipt are both on screen.');
  } finally {
    await context.close();
  }
}

async function lostImport(browser) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const page = await context.newPage();
  const ids = [];
  const sample = page.getByRole('button', { name: 'Try a synthetic receipt' });
  const recovery = page.getByRole('button', { name: 'Recover import' });
  const alert = page.getByRole('alert').filter({ hasText: /did not confirm your import/ });
  const total = page.getByLabel('Printed total', { exact: true });
  let drop = true;
  let posts = 0;

  async function saved() {
    const result = await (await fetch(url + documents)).json();
    return result.documents;
  }

  try {
    await page.route('**/api/v1/documents?**', async route => {
      posts++;
      if (!drop) return route.continue();
      const response = await route.fetch();
      assert.equal(response.status(), 202);
      ids.push((await response.json()).documentId);
      await route.abort('failed');
    });
    await page.goto(url);
    for (const scenario of ['immediate', 'delayed', 'reload']) {
      if (scenario === 'reload') {
        await page.getByLabel('Choose a receipt').setInputFiles('evaluation/images/grocer-01.jpg');
        await page.getByRole('button', { name: 'Import receipt', exact: true }).click();
      } else {
        await sample.click();
      }
      await alert.waitFor();
      const id = ids.at(-1);
      assert.ok(id);
      assert.equal(posts, ids.length);
      if (scenario === 'delayed') {
        const deadline = Date.now() + 20_000;
        while (!(await saved()).some(item => item.documentId === id && item.status === 'needs_review')) {
          assert.ok(Date.now() < deadline, 'Accepted OCR did not finish');
          await delay(100);
        }
      }
      if (scenario === 'reload') {
        const stored = await page.evaluate(() => JSON.parse(sessionStorage.getItem('receipt-desk.pending-import')));
        assert.deepEqual(Object.keys(stored).sort(), ['expiresAt', 'extractor', 'id', 'locale', 'mode']);
        await page.reload();
        await page.setViewportSize({ width: 320, height: 740 });
        await recovery.waitFor();
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
        await axe(page);
      }
      const [resolved] = await Promise.all([
        page.waitForResponse(response => response.url().includes('/api/v1/imports/')),
        recovery.press('Enter'),
      ]);
      assert.equal(resolved.status(), 200);
      assert.equal((await resolved.json()).documentId, id);
      await total.waitFor();
      assert.equal(await total.inputValue(), '8.84');
      assert.equal(posts, ids.length, 'Recovery must avoid repeating the POST');
      assert.equal((await saved()).length, ids.length);
    }

    // The same file or sample can be imported as a fresh operation on purpose.
    drop = false;
    const [repeat] = await Promise.all([
      page.waitForResponse(response => response.request().method() === 'POST' && response.url().includes(documents)),
      sample.click(),
    ]);
    const repeatedId = (await repeat.json()).documentId;
    assert.ok(!ids.includes(repeatedId));
    ids.push(repeatedId);
    await total.waitFor();
    const [reloaded] = await Promise.all([
      page.waitForResponse(response => response.url() === url + documents),
      page.reload(),
    ]);
    assert.deepEqual((await reloaded.json()).documents.map(item => item.documentId).sort(), [...ids].sort());
    console.log('Dropped 202 recovered immediately, after OCR, and after reload at 320px. Intentional repeat created a new receipt.');
  } finally {
    await context.close();
    for (const item of await saved()) {
      const response = await fetch(url + documents + '/' + item.documentId, { method: 'DELETE', headers: writeHeaders });
      assert.equal(response.status, 204);
    }
  }
}

try {
  await ready();
  const channel = process.env.RECEIPT_BROWSER_CHANNEL ?? (process.platform === 'win32' && !process.env.CI ? 'msedge' : undefined);
  browser = await chromium.launch({ ...(channel ? { channel } : {}), headless: true });
  await phoneSample(browser);
  await lostImport(browser);
  const desktop = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
  const page = await desktop.newPage();
  page.setDefaultTimeout(20000);
  const external = [];
  const errors = [];
  page.on('request', request => {
    if (/^(https?|wss?):/.test(request.url()) && !request.url().startsWith(url + '/')) external.push(request.url());
  });
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error' && !(message.location().url.endsWith('/review') && /422/.test(message.text()))) errors.push({ path: new URL(message.location().url || url).pathname, message: message.text() }); });
  await page.goto(url);
  await page.getByRole('link', { name: 'Skip to workspace' }).waitFor({ state: 'attached' });
  const capabilitiesURL = '**/api/v1/capabilities';
  const privacy = await browser.newPage();
  let refusedCapabilities = true;
  let uploadRequests = 0;
  let cameraStarts = 0;
  privacy.on('filechooser', async chooser => {
    cameraStarts++;
    await chooser.setFiles([]);
  });
  privacy.on('request', request => {
    if (request.method() === 'POST' && request.url().includes(documents)) uploadRequests++;
  });
  await privacy.route(capabilitiesURL, route => refusedCapabilities ? route.fulfill({ status: 503 }) : route.continue());
  await privacy.goto(url);
  assert.equal(await privacy.getByText('Local workspace', { exact: true }).count(), 0);
  assert.equal(await privacy.getByLabel('Choose a receipt').count(), 0);
  assert.equal(await privacy.getByRole('button', { name: 'Take photo with camera' }).count(), 0);
  await privacy.locator('form').evaluate(form => {
    const data = new globalThis.DataTransfer();
    data.items.add(new File(['synthetic'], 'test.jpg', { type: 'image/jpeg' }));
    const accepted = form.dispatchEvent(new globalThis.DragEvent('drop', {
      dataTransfer: data, bubbles: true, cancelable: true,
    }));
    form.requestSubmit();
    if (accepted) throw new Error('The dropped file could trigger browser navigation');
  });
  assert.equal(uploadRequests, 0);
  assert.equal(cameraStarts, 0);
  refusedCapabilities = false;
  await privacy.getByRole('button', { name: 'Retry connection' }).click();
  await privacy.getByLabel('Choose a receipt').waitFor();
  await privacy.getByText(/review data expires after 24 hours/).waitFor();
  await privacy.getByLabel('Choose a receipt').setInputFiles('evaluation/images/grocer-01.jpg');
  refusedCapabilities = true;
  await privacy.getByRole('button', { name: 'Import receipt', exact: true }).click();
  await privacy.getByRole('button', { name: 'Retry connection' }).waitFor();
  assert.equal(uploadRequests, 0);
  assert.equal(cameraStarts, 0);
  await privacy.close();
  await page.keyboard.press('Tab');
  assert.equal(await page.locator(':focus').textContent(), 'Skip to workspace');
  await axe(page);
  const [intake] = await Promise.all([
    page.waitForResponse(response => response.url().includes(documents) && response.request().method() === 'POST'),
    page.getByRole('button', { name: 'Try a synthetic receipt' }).click(),
  ]);
  assert.equal(intake.status(), 202);
  const { documentId } = await intake.json();
  const documentURL = url + documents + '/' + documentId;
  const total = page.getByLabel('Printed total', { exact: true });
  await total.waitFor();
  assert.equal(await total.inputValue(), '8.84');
  assert.ok(await page.getByText(/differs.*0\.20 USD/).isVisible());
  const originalEvidence = page.getByRole('button', { name: /OCR 8\.84/ });
  await originalEvidence.focus();
  await page.keyboard.press('Enter');
  assert.equal(await originalEvidence.getAttribute('aria-pressed'), 'true');
  await page.getByText('OCR words and positions').click();
  const tokenButton = page.getByRole('button', { name: /^8\.84 .*box/ });
  assert.ok(await tokenButton.isVisible());
  await page.getByText('OCR words and positions').click();
  const before = await (await fetch(documentURL)).json();
  const token = before.tokens.find(entry => entry.id === before.proposal.sources.total.tokenIds[0]);
  assert.equal(token.text, '8.84');
  assert.equal(token.box.length, 4);
  assert.equal(before.proposal.differenceMinor, 20);
  const save = page.getByRole('button', { name: 'Confirm and save' });
  assert.ok(await save.isDisabled());
  assert.equal((await fetch(documentURL + '/export')).status, 409);
  assert.equal((await fetch(documentURL, { method: 'DELETE' })).status, 403);
  assert.equal((await fetch(documentURL, { headers: { Origin: 'http://localhost:10' } })).status, 403);
  assert.equal((await fetch(documentURL, { headers: { 'Sec-Fetch-Site': 'cross-site' } })).status, 403);
  await page.getByRole('button', { name: 'Original', exact: true }).click();
  await page.getByRole('img', { name: /^Original receipt page 1/ }).waitFor();
  await page.getByRole('button', { name: 'Corrected', exact: true }).click();
  await axe(page);
  await page.screenshot({ path: resolve(artifacts, 'discrepancy.png'), fullPage: true });

  const confirmed = page.getByRole('checkbox', { name: /I verified the printed total/ });
  await confirmed.check();
  const [rejected] = await Promise.all([
    page.waitForResponse(response => response.url().endsWith('/review') && response.status() === 422),
    save.click(),
  ]);
  assert.equal((await rejected.json()).detail, 'discrepancy_confirmation_required');
  await page.getByRole('alert').filter({ hasText: /reviewed amounts still differ/ }).waitFor();
  await total.fill('8.64');
  assert.ok(await save.isDisabled());
  await confirmed.check();
  await save.click();
  await page.getByText('Saved review v1').waitFor();
  const after = await (await fetch(documentURL)).json();
  assert.deepEqual(after.tokens.find(entry => entry.id === token.id), token);
  assert.equal(after.review.values.total, 864);
  assert.equal(after.review.differenceMinor, 0);
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('link', { name: 'Download JSON' }).click(),
  ]);
  const data = JSON.parse(await readFile(await download.path(), 'utf8'));
  assert.equal(data.totalMinor, 864);
  assert.equal(data.reviewVersion, 1);
  assert.ok(!('tokens' in data) && !('pages' in data));
  const [csvDownload] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('link', { name: 'Download CSV' }).click(),
  ]);
  assert.match(await readFile(await csvDownload.path(), 'utf8'), /Apples,325/);
  const stale = await fetch(documentURL + '/review', {
    method: 'PATCH', headers: writeHeaders,
    body: JSON.stringify({ version: 0, merchant: 'Birch Market', total: '8.64', items: [], confirmed: true }),
  });
  assert.equal(stale.status, 409);
  await page.reload();
  await page.getByRole('button', { name: /Birch Market.*Confirmed/ }).click();
  await page.getByText('Saved review v1').waitFor();
  await axe(page);
  await page.screenshot({ path: resolve(artifacts, 'confirmed.png'), fullPage: true });

  await page.setViewportSize({ width: 320, height: 740 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
  await axe(page);
  await page.screenshot({ path: resolve(artifacts, 'narrow.png'), fullPage: true });
  await page.getByRole('button', { name: 'Delete receipt', exact: true }).click();
  assert.equal(await page.locator(':focus').textContent(), 'Cancel');
  await page.keyboard.press('Enter');
  assert.equal(await page.locator(':focus').textContent(), 'Delete receipt');
  await page.getByRole('button', { name: 'Delete receipt', exact: true }).click();
  await page.getByRole('button', { name: 'Delete receipt permanently' }).click();
  await page.getByText('Ready to review a receipt?').waitFor();
  assert.equal((await fetch(documentURL)).status, 404);
  assert.equal((await fetch(documentURL + '/pages/0/original')).status, 404);
  assert.equal((await fetch(documentURL + '/export')).status, 404);

  await page.getByLabel('Choose a receipt').setInputFiles('evaluation/images/kiosk-01.jpg');
  const camAccept = await page.locator('input#receipt-camera').getAttribute('capture');
  assert.equal(camAccept, 'environment');
  await page.getByLabel('Receipt format').selectOption('de-DE');
  await page.getByRole('button', { name: 'Import receipt', exact: true }).click();
  await total.waitFor();
  const manifest = JSON.parse(await readFile('evaluation/manifest.json', 'utf8'));
  const commaFixture = manifest.fixtures.find(fixture => fixture.id === 'kiosk-01');
  assert.equal(await total.inputValue(), new Intl.NumberFormat('de-DE', { minimumFractionDigits: 2 })
    .format(commaFixture.fields.total / 100));
  await page.getByRole('button', { name: 'Adjust corners' }).click();
  const tlCorner = page.getByRole('button', { name: /^Top-left corner/ });
  await tlCorner.waitFor();
  await axe(page);
  await tlCorner.focus();
  await page.keyboard.press('ArrowRight');
  await Promise.all([
    page.waitForResponse(response => response.url().endsWith('/corners') && response.status() === 200),
    page.getByRole('button', { name: 'Apply corners and re-read' }).click(),
  ]);
  await total.waitFor();
  await confirmed.check();
  await save.click();
  await page.getByText('Saved review v1').waitFor();
  await page.getByRole('button', { name: 'Delete receipt', exact: true }).click();
  await page.getByRole('button', { name: 'Delete receipt permanently' }).click();
  await page.getByText('Ready to review a receipt?').waitFor();

  await Promise.all([
    page.waitForResponse(response => response.url().includes(documents) && response.request().method() === 'POST'),
    page.getByRole('button', { name: 'Load CORD sample' }).click(),
  ]);
  await total.waitFor();
  assert.equal(await total.inputValue(), '23000');
  await page.getByRole('button', { name: 'Delete receipt', exact: true }).click();
  await page.getByRole('button', { name: 'Delete receipt permanently' }).click();
  await page.getByText('Ready to review a receipt?').waitFor();

  // OCR-P2-1: creased receipt journey, discrepancy fix (88 -> 88000), cancellation & recovery, verified exports.
  const fs = await import('node:fs');
  const path = await import('node:path');
  const { spawn: spawnChild } = await import('node:child_process');
  const uiShotDir = artifacts;
  fs.mkdirSync(uiShotDir, { recursive: true });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.screenshot({ path: path.join(uiShotDir, 'workspace-empty.png'), fullPage: false });

  await page.getByLabel('Real receipt sample (CORD v2)').selectOption('cord-crease-04');
  await Promise.all([
    page.waitForResponse(response => response.url().includes(documents) && response.request().method() === 'POST'),
    page.getByRole('button', { name: 'Load CORD sample' }).click(),
  ]);
  await total.waitFor();
  assert.equal(await total.inputValue(), '88');
  await page.getByText(/87,?912/).waitFor();
  await page.screenshot({ path: path.join(uiShotDir, 'crease-discrepancy.png'), fullPage: true });

  // Cancel corner editor without reprocessing.
  await page.getByRole('button', { name: 'Adjust corners' }).click();
  await page.getByRole('button', { name: 'Apply corners and re-read' }).waitFor();
  await page.screenshot({ path: path.join(uiShotDir, 'corner-editor.png'), fullPage: true });
  await page.getByRole('button', { name: 'Cancel' }).click();
  assert.equal(await page.getByRole('button', { name: 'Apply corners and re-read' }).count(), 0);

  // Edit total temporarily then discard unsaved edits.
  await total.fill('999');
  await page.getByRole('button', { name: 'Discard unsaved edits' }).click();
  assert.equal(await total.inputValue(), '88');

  // Cancel permanent delete confirmation.
  await page.getByRole('button', { name: 'Delete receipt', exact: true }).click();
  await page.getByRole('button', { name: 'Delete receipt permanently' }).waitFor();
  await page.getByRole('button', { name: 'Cancel' }).click();
  assert.equal(await total.inputValue(), '88');

  // Fix split-line crease total (88 -> 88000), confirm, and verify JSON + CSV downloads.
  await total.fill('88000');
  await page.getByLabel('I verified the printed total and reviewed these fields.').check();
  await Promise.all([
    page.waitForResponse(response => response.url().includes('/review') && response.request().method() === 'PATCH'),
    page.getByRole('button', { name: 'Confirm and save' }).click(),
  ]);
  await page.getByText('Review saved. JSON and CSV are ready to download.').waitFor();
  const [jsonDl] = await Promise.all([
    page.waitForEvent('download'),
    page.locator('a, button', { hasText: 'Download JSON' }).click(),
  ]);
  const jsonText = fs.readFileSync(await jsonDl.path(), 'utf-8');
  const exported = JSON.parse(jsonText);
  assert.equal(exported.totalMinor, 88000);
  assert.equal(exported.differenceMinor, 0);

  const [csvDl] = await Promise.all([
    page.waitForEvent('download'),
    page.locator('a, button', { hasText: 'Download CSV' }).click(),
  ]);
  const csvText = fs.readFileSync(await csvDl.path(), 'utf-8');
  assert.ok(csvText.includes('88000'), 'Confirmed 88000 total missing from exported CSV');

  await page.screenshot({ path: path.join(uiShotDir, 'workspace-desktop.png'), fullPage: true });
  await page.setViewportSize({ width: 320, height: 740 });
  const overflow320 = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
  assert.equal(overflow320, false, 'Horizontal overflow at 320px width after crease review');
  await page.screenshot({ path: path.join(uiShotDir, 'workspace-mobile.png'), fullPage: false });
  await page.setViewportSize({ width: 1440, height: 1000 });

  await page.getByRole('button', { name: 'Delete receipt', exact: true }).click();
  await page.getByRole('button', { name: 'Delete receipt permanently' }).click();
  await page.getByText('Ready to review a receipt?').waitFor();

  const refused = await fetch(url + documents, { method: 'POST', headers: writeHeaders, body: Buffer.alloc(8_388_609) });
  assert.equal(refused.status, 413);
  async function* oversizedStream() {
    for (let offset = 0; offset < 9; offset++) yield Buffer.alloc(1024 * 1024);
  }
  const streamed = await fetch(url + documents, {
    method: 'POST', headers: writeHeaders, body: oversizedStream(), duplex: 'half',
  });
  assert.equal(streamed.status, 413);
  const bad = await fetch(url + documents, { method: 'POST', headers: writeHeaders, body: '%PDF-corrupt' });
  assert.equal(bad.status, 202);
  const { documentId: invalidId } = await bad.json();
  const invalidURL = url + documents + '/' + invalidId;
  let invalid;
  for (let i = 0; i < 40; i++) {
    invalid = await (await fetch(invalidURL)).json();
    if (invalid.status === 'failed') break;
    await delay(150);
  }
  assert.equal(invalid.errorCode, 'corrupt_input');
  assert.equal((await fetch(invalidURL, { method: 'DELETE', headers: writeHeaders })).status, 204);
  assert.deepEqual((await (await fetch(url + documents)).json()).documents, []);
  assert.deepEqual(external, []);
  assert.deepEqual(errors, []);

  // Isolated demo-mode browser verification: sample-only UI + per-visitor isolation + session clear.
  const pythonBin = process.env.RECEIPT_PYTHON || (
    process.platform === 'win32'
      ? path.resolve('.venv/Scripts/python.exe')
      : path.resolve('.venv/bin/python')
  );
  const spawnUvicorn = (port, extraEnv) => {
    const child = spawnChild(
      pythonBin,
      ['-m', 'uvicorn', 'backend.app:app', '--host', '127.0.0.1', '--port', String(port), '--log-level', 'warning'],
      { env: { ...process.env, ...extraEnv }, stdio: 'ignore' },
    );
    return child;
  };
  const stopChild = async (child, dirs) => {
    if (child.exitCode === null) {
      const done = new Promise(resolve => child.once('exit', resolve));
      child.kill();
      await Promise.race([done, delay(3000)]);
    }
    for (const dir of dirs) {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  };
  const waitHealthy = async (baseUrl, healthPath = '/health/live') => {
    for (let i = 0; i < 80; i++) {
      try {
        const res = await fetch(baseUrl + healthPath);
        if (res.status > 0) return res;
      } catch {
        // Server still binding.
      }
      await delay(150);
    }
    throw new Error(`Timed out waiting for ${baseUrl}${healthPath}`);
  };

  const demoUrl = 'http://127.0.0.1:8151';
  const demoChild = spawnUvicorn(8151, {
    RECEIPT_MODE: 'demo',
    RECEIPT_HOST: '127.0.0.1',
    RECEIPT_DEMO_UPLOADS_ENABLED: '0',
    RECEIPT_DEMO_RATE_LIMIT: '20',
    RECEIPT_PROFILE: 'e2e-demo-' + process.pid,
    RECEIPT_SESSION_SECRET: 'e2e-demo-secret',
  });
  let ctxA;
  let ctxB;
  try {
    await waitHealthy(demoUrl, '/health/ready');
    ctxA = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    ctxB = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    const pageA = await ctxA.newPage();
    const pageB = await ctxB.newPage();
    const demoErrors = [];
    pageA.on('pageerror', err => demoErrors.push(err.message));
    pageB.on('pageerror', err => demoErrors.push(err.message));

    await pageA.clock.install();
    let responseMode = '503';
    let unsolicitedWrites = 0;
    let demoPickers = 0;
    pageA.on('request', request => {
      if (request.method() === 'POST' && request.url().includes(documents)) unsolicitedWrites++;
    });
    pageA.on('filechooser', chooser => { demoPickers++; void chooser.setFiles([]); });
    await pageA.route(capabilitiesURL, route => {
      if (responseMode === '503') return route.fulfill({ status: 503 });
      if (responseMode === 'invalid') return route.fulfill({ json: { mode: 'local', demoUploadsEnabled: true } });
      return route.continue();
    });
    async function assertIntakeUnavailable() {
      await pageA.getByRole('button', { name: 'Retry connection' }).waitFor();
      assert.equal(await pageA.getByText('Local workspace', { exact: true }).count(), 0);
      assert.equal(await pageA.getByText(/expires automatically within/).count(), 0);
      assert.equal(await pageA.locator('input[type=file]').count(), 0);
      await pageA.locator('form').evaluate(form => form.requestSubmit());
      assert.equal(unsolicitedWrites, 0);
      assert.equal(demoPickers, 0);
    }
    await pageA.goto(demoUrl);
    await assertIntakeUnavailable();
    responseMode = 'invalid';
    await pageA.getByRole('button', { name: 'Retry connection' }).click();
    await assertIntakeUnavailable();
    responseMode = 'verified';
    await pageA.getByRole('button', { name: 'Retry connection' }).click();
    await pageA.getByText(/Only bundled samples are accepted.*30 minutes/).waitFor();
    await pageA.waitForFunction(() => !document.querySelector('.intake fieldset')?.disabled, null, { timeout: 75000 });
    responseMode = '503';
    await pageA.clock.fastForward(61_000);
    await assertIntakeUnavailable();
    responseMode = 'verified';
    await pageA.getByRole('button', { name: 'Retry connection' }).click();
    await pageA.getByText('Public demo is restricted to bundled sample receipts. Run Receipt Desk locally to scan your own files.').waitFor();
    assert.equal(await pageA.getByRole('button', { name: 'Import receipt' }).count(), 0);
    await pageA.screenshot({ path: path.join(uiShotDir, 'demo-mode.png'), fullPage: false });

    await pageB.goto(demoUrl);
    await pageB.getByText('Ready to review a receipt?').waitFor();

    // Visitor A loads synthetic sample while Visitor B stays isolated.
    await Promise.all([
      pageA.waitForResponse(r => r.url().includes(documents) && r.request().method() === 'POST'),
      pageA.getByRole('button', { name: 'Try a synthetic receipt' }).click(),
    ]);
    await pageA.getByRole('textbox', { name: 'Printed total' }).waitFor();

    await pageB.reload();
    await pageB.getByText('Ready to review a receipt?').waitFor();

    // Visitor B loads a CORD sample; clearing A retains B's workspace.
    await Promise.all([
      pageB.waitForResponse(r => r.url().includes(documents) && r.request().method() === 'POST'),
      pageB.getByRole('button', { name: 'Load CORD sample' }).click(),
    ]);
    await pageB.getByRole('textbox', { name: 'Printed total' }).waitFor();
    assert.equal(await pageB.getByRole('textbox', { name: 'Printed total' }).inputValue(), '23000');

    await Promise.all([
      pageA.waitForResponse(r => r.url().includes('/api/v1/session') && r.request().method() === 'DELETE'),
      pageA.getByRole('button', { name: 'Delete demo data' }).click(),
    ]);
    await pageA.getByText('All temporary demo data was deleted.').waitFor();

    await pageB.reload();
    await pageB.getByRole('button', { name: /Tnet/i }).click();
    await pageB.getByRole('textbox', { name: 'Printed total' }).waitFor();
    assert.equal(await pageB.getByRole('textbox', { name: 'Printed total' }).inputValue(), '23000');
    await pageB.locator('canvas').first().waitFor();
    const canvasBox = await pageB.locator('canvas').first().boundingBox();
    assert.ok(canvasBox && canvasBox.width > 100 && canvasBox.height > 100);
    assert.equal(await pageB.getByText(/expired or is unavailable/).count(), 0);
    assert.deepEqual(demoErrors, []);
  } finally {
    if (ctxA) await ctxA.close();
    if (ctxB) await ctxB.close();
    await stopChild(demoChild, [path.resolve('.local', 'e2e-demo-' + process.pid)]);
  }

  // Missing-model startup UI check with empty DOCTR_CACHE_DIR.
  const emptyCache = path.resolve('.local', 'e2e-empty-cache-' + process.pid);
  fs.mkdirSync(emptyCache, { recursive: true });
  const missingUrl = 'http://127.0.0.1:8152';
  const missingChild = spawnUvicorn(8152, {
    RECEIPT_MODE: 'local',
    RECEIPT_HOST: '127.0.0.1',
    DOCTR_CACHE_DIR: emptyCache,
    RECEIPT_PROFILE: 'e2e-missing-' + process.pid,
  });
  let ctxM;
  try {
    await waitHealthy(missingUrl, '/health/live');
    const readyRes = await fetch(missingUrl + '/health/ready');
    assert.equal(readyRes.status, 503);
    assert.equal((await readyRes.json()).ocr.status, 'missing_weights');

    ctxM = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    const pageM = await ctxM.newPage();
    const missingErrors = [];
    pageM.on('pageerror', err => missingErrors.push(err.message));

    await pageM.goto(missingUrl);
    await pageM.getByText('Local OCR models are not prepared').waitFor();
    assert.equal(await pageM.getByRole('button', { name: 'Import receipt' }).isDisabled(), true);
    assert.equal(await pageM.getByRole('button', { name: 'Try a synthetic receipt' }).isDisabled(), true);
    await pageM.screenshot({ path: path.join(uiShotDir, 'missing-models.png'), fullPage: false });
    assert.deepEqual(missingErrors, []);
  } finally {
    if (ctxM) await ctxM.close();
    await stopChild(missingChild, [emptyCache, path.resolve('.local', 'e2e-missing-' + process.pid)]);
  }

  console.log('Edge passed import, OCR discrepancy, crease fix, cancel/recovery, demo isolation, missing-model banner, provenance, keyboard, confirmed JSON/CSV, reload, 320px reflow, axe, delete, real comma-locale OCR, and invalid uploads.');
} finally {
  if (browser) await browser.close();
  if (parent.exitCode === null) parent.kill();
  await exited;
}
