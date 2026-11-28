// 사용: node build.mjs [nursing|chem|biz|calc ...]  (인자 없으면 전부)
// 결과: app/infrastructure/sources/sample_data/<folder>/{submission.pdf|png, blocks.json, variants/NN/...}
// 미리보기(상자 그린 PNG)는 PREVIEW_DIR 환경 변수가 있으면 그 아래에 만든다.
import path from "node:path";
import { fileURLToPath } from "node:url";
import { renderSubmission, closeBrowser } from "./lib/render.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const SAMPLE_DATA = path.resolve(here, "../../app/infrastructure/sources/sample_data");
const PREVIEW_DIR = process.env.PREVIEW_DIR;

const ALL = ["nursing", "chem", "biz", "calc"];
const wanted = process.argv.slice(2).length ? process.argv.slice(2) : ALL;

let failed = false;
for (const name of wanted) {
  const mod = await import(`./samples/${name}.mjs`);
  for (const v of mod.variants) {
    const outDir = v.dir ? path.join(SAMPLE_DATA, mod.folder, "variants", v.dir) : path.join(SAMPLE_DATA, mod.folder);
    const tag = v.dir ? `v${v.dir}` : "main";
    const previewPrefix = PREVIEW_DIR ? path.join(PREVIEW_DIR, mod.folder, tag) : undefined;
    const { pages, problems } = await renderSubmission({ html: mod.html(v), format: mod.format, outDir, previewPrefix });
    const n = pages.reduce((s, p) => s + p.blocks.length, 0);
    console.log(`${mod.folder}/${tag}: ${pages.length}쪽, 블록 ${n}개`);
    for (const pr of problems) {
      console.log(`  ! ${pr}`);
      failed = true;
    }
  }
}
await closeBrowser();
if (failed) process.exitCode = 1;
