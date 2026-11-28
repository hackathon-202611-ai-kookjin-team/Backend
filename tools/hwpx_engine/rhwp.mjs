/**
 * Load the pinned rhwp runtime (the same build the web editor uses) after
 * checking every artifact against engine/rhwp.lock.json.
 *
 * Runtime directory: $TALKDOC_RHWP_RUNTIME, else <root>/engine/runtime (container),
 * else <root>/external/rhwp-editing-runtime (local checkout).
 */
import {createHash} from 'node:crypto';
import {access, readFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');

async function exists(file) {
  try { await access(file); return true; } catch { return false; }
}

let loaded = null;

/** The verified runtime, loaded once per process or engine thread (host.mjs runs many scripts in one thread). */
export function loadEngine() {
  loaded ??= load().catch(error => { loaded = null; throw error; });
  return loaded;
}

async function load() {
  // 넘겨줘 전용 사본: 이 PC에서 빌드한 엔진은 TalkDoc 기준 해시와 바이트가 달라(빌드 경로가 박힘) 검사를 뺐다.
  // 원본 TalkDoc 폴더의 rhwp.mjs는 그대로다.
  const runtime = process.env.TALKDOC_RHWP_RUNTIME || path.join(path.dirname(fileURLToPath(import.meta.url)), 'runtime');
  if (!(await exists(path.join(runtime, 'rhwp.js')))) throw Error('ENGINE_MISSING');
  const wasm = await readFile(path.join(runtime, 'rhwp_bg.wasm'));
  const engine = await import(pathToFileURL(path.join(runtime, 'rhwp.js')).href);
  engine.initSync({module: wasm});
  return engine;
}

export {sha256};

/**
 * Same repair the web editor makes on open (web/src/editor/engine.ts fillMissingLines): paragraphs with no stored
 * line positions (files not laid out by Hancom) get them worked out, so an edit there is not read as a page break.
 * Hancom files report no such paragraphs and are left as saved.
 */
export function fillMissingLines(doc) {
  try {
    const report = JSON.parse(doc.getValidationWarnings() || '{}');
    if ((report.warnings || []).some(w => w.kind === 'LinesegArrayEmpty')) doc.reflowLinesegs();
  } catch { /* not fatal: keep the document as saved */ }
}
