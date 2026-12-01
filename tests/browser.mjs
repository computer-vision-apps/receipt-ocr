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
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline && parent.exitCode === null) {
    const response = await fetch(url + '/health/live').catch(() => null);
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

try {
  await ready();
  const channel = process.env.RECEIPT_BROWSER_CHANNEL ?? (process.platform === 'win32' && !process.env.CI ? 'msedge' : undefined);
  browser = await chromium.launch({ ...(channel ? { channel } : {}), headless: true });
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
  console.log('Edge passed import, OCR discrepancy, provenance, keyboard, confirmed JSON/CSV, reload, 320px reflow, axe, delete, real comma-locale OCR, and invalid uploads.');
} finally {
  if (browser) await browser.close();
  if (parent.exitCode === null) parent.kill();
  await exited;
}
