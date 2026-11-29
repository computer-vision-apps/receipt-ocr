import { createWorker, OEM, PSM } from 'tesseract.js';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';

const require = createRequire(import.meta.url);
const engineRequire = createRequire(require.resolve('tesseract.js'));
const langPath = join(dirname(require.resolve('@tesseract.js-data/eng/package.json')), '4.0.0_best_int');
const maxInput = 12 * 1024 * 1024;
const chunks = [];
let bytes = 0;
for await (const chunk of process.stdin) {
  bytes += chunk.length;
  if (bytes > maxInput) process.exit(2);
  chunks.push(chunk);
}
const worker = await createWorker('eng', OEM.LSTM_ONLY, {
  langPath,
  cacheMethod: 'none',
  corePath: dirname(engineRequire.resolve('tesseract.js-core/package.json')),
});
try {
  await worker.setParameters({ tessedit_pageseg_mode: PSM.SINGLE_BLOCK, user_defined_dpi: '180' });
  const { data } = await worker.recognize(Buffer.concat(chunks), {}, { text: false, tsv: true });
  if (Buffer.byteLength(data.tsv) > 384 * 1024) process.exitCode = 2;
  else process.stdout.write(data.tsv);
} finally {
  await worker.terminate();
}
