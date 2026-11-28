// 사용: node validate.mjs [nursing_care chem_lab ...]  (인자 없으면 네 폴더 전부)
// demo.json의 find(앵커·탭)가 본 제출물과 모든 variant에서 의도한 블록 하나로 풀리는지,
// 상자가 0~1 안에 있고 겹치지 않는지, PDF 쪽수·PNG 크기가 blocks.json과 맞는지 확인한다.
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const SAMPLE_DATA = path.resolve(here, "../../app/infrastructure/sources/sample_data");

// 질문 i의 [앵커, 탭] 블록 label이 이 글자로 시작해야 한다.
const EXPECT = {
  nursing_care: [["2쪽 표 3", "1쪽 표 1"], ["2쪽 표 4", "2쪽 둘째 문단"], ["3쪽 둘째 문단", "3쪽 표 5"]],
  chem_lab: [["2쪽 그림 1", "2쪽 표 1"], ["3쪽 계산", "3쪽 표 2"], ["3쪽 셋째 문단 · 고찰(오차", "3쪽 넷째 문단 · 결론"]],
  biz_case: [["2번 슬라이드 · 매장 수", "2번 슬라이드 · 점포당 매출 감소"], ["3번 슬라이드 · 5 Forces", "3번 슬라이드 · 구매자 설문"], ["5번 슬라이드 · 제안", "5번 슬라이드 · KPI"]],
  calc_handwriting: [["풀이 2번째 줄", "풀이 메모"], ["풀이 5번째 줄", "풀이 6번째 줄"], ["그래프 스케치", "최종 답"]],
};
const SIZES = { nursing_care: 6, chem_lab: 4, biz_case: 3, calc_handwriting: 3 };
const VERDICTS = new Set(["understood", "partial", "not_explained"]);
const LENSES = new Set(["근거", "과정", "바꿔 보기", "연결", "대안"]);
const KINDS = new Set(["text", "table", "figure", "handwriting"]);

const folders = process.argv.slice(2).length ? process.argv.slice(2) : Object.keys(EXPECT);
let errors = 0;
const err = (m) => {
  errors += 1;
  console.log(`  ✗ ${m}`);
};

function resolve(blocks, ref) {
  const page = blocks.pages.find((p) => p.page === ref.page);
  if (!page) return null;
  return page.blocks.find((b) => (!ref.kind || b.kind === ref.kind) && b.text.includes(ref.find)) ?? null;
}

function checkBlocks(where, blocks, file) {
  for (const p of blocks.pages) {
    if (!(p.width > 0 && p.height > 0)) err(`${where} 쪽 ${p.page} 크기 없음`);
    p.blocks.forEach((b, i) => {
      if (b.block !== i + 1) err(`${where} 쪽 ${p.page} 블록 번호가 1부터 이어지지 않음`);
      if (!KINDS.has(b.kind)) err(`${where} 블록 ${b.label} kind=${b.kind}`);
      const [x0, y0, x1, y1] = b.box;
      if (!(0 <= x0 && x0 < x1 && x1 <= 1 && 0 <= y0 && y0 < y1 && y1 <= 1)) err(`${where} ${b.label} 상자 범위 ${b.box}`);
      if (!b.label || /\{|undefined/.test(b.label)) err(`${where} label 이상: ${b.label}`);
    });
    for (let i = 0; i < p.blocks.length; i++)
      for (let j = i + 1; j < p.blocks.length; j++) {
        const a = p.blocks[i].box, c = p.blocks[j].box;
        const w = Math.min(a[2], c[2]) - Math.max(a[0], c[0]);
        const h = Math.min(a[3], c[3]) - Math.max(a[1], c[1]);
        if (w > 0.0005 && h > 0.0005) err(`${where} 겹침: ${p.blocks[i].label} ↔ ${p.blocks[j].label}`);
      }
  }
  if (file.endsWith(".pdf")) {
    const info = execFileSync("pdfinfo", [file]).toString();
    const pages = Number(/Pages:\s+(\d+)/.exec(info)[1]);
    const [, w, h] = /Page size:\s+([\d.]+) x ([\d.]+)/.exec(info);
    if (pages !== blocks.pages.length) err(`${where} PDF ${pages}쪽 ≠ blocks ${blocks.pages.length}쪽`);
    if (Math.abs(w - blocks.pages[0].width) > 1.5 || Math.abs(h - blocks.pages[0].height) > 1.5) err(`${where} PDF 크기 ${w}×${h} ≠ ${blocks.pages[0].width}×${blocks.pages[0].height}`);
  } else {
    const buf = fs.readFileSync(file);
    const w = buf.readUInt32BE(16), h = buf.readUInt32BE(20);
    if (w !== blocks.pages[0].width || h !== blocks.pages[0].height) err(`${where} PNG ${w}×${h} ≠ blocks`);
  }
}

for (const folder of folders) {
  console.log(`■ ${folder}`);
  const dir = path.join(SAMPLE_DATA, folder);
  const demoRaw = fs.readFileSync(path.join(dir, "demo.json"), "utf8");
  if (demoRaw.includes("부정행위")) err("demo.json에 금지어");
  const demo = JSON.parse(demoRaw);
  const a = demo.assignment;
  if (!demo.id || !demo.major || !demo.title) err("id/major/title 없음");
  if (!a?.course || !a?.title || !a?.instructions || !Array.isArray(a?.goals)) err("assignment 필드 없음");
  if (a.goals.length < 2 || a.goals.length > 4) err("goals 2~4개 아님");

  const subs = [{ where: "본 제출물", dir }];
  const vdir = path.join(dir, "variants");
  const vs = fs.existsSync(vdir) ? fs.readdirSync(vdir).filter((d) => /^\d\d$/.test(d)).sort() : [];
  if (vs.length !== SIZES[folder]) err(`variants ${vs.length}개 (기대 ${SIZES[folder]})`);
  for (const v of vs) subs.push({ where: `variants/${v}`, dir: path.join(vdir, v) });

  const goalsUsed = new Set();
  let visual = 0;
  demo.questions.forEach((q, qi) => {
    const tag = `질문 ${qi + 1}`;
    if (!(Number.isInteger(q.goal) && q.goal >= 0 && q.goal < a.goals.length)) err(`${tag} goal 범위`);
    goalsUsed.add(q.goal);
    if (!LENSES.has(q.lens)) err(`${tag} lens=${q.lens}`);
    if (["table", "figure"].includes(q.anchor.kind)) visual += 1;
    for (const k of ["topic", "prompt", "intent"]) if (!q[k]) err(`${tag} ${k} 없음`);
    if (!(q.concepts?.length >= 2 && q.concepts.length <= 4)) err(`${tag} concepts 2~4개 아님`);
    if (!(q.interjections?.length >= 1 && q.interjections.length <= 2)) err(`${tag} interjections 1~2개 아님`);
    if (!q.tap?.prompt || !q.tap?.target) err(`${tag} tap 없음`);
    for (const pk of ["strong", "partial", "weak", "relayed"]) {
      const p = q.profiles?.[pk];
      if (!p) { err(`${tag} 프로필 ${pk} 없음`); continue; }
      if (!VERDICTS.has(p.verdict)) err(`${tag} ${pk} verdict`);
      if (!p.summary) err(`${tag} ${pk} summary`);
      if (!(p.turns?.length >= 2 && p.turns.length <= 3)) err(`${tag} ${pk} turns 수 ${p.turns?.length}`);
      p.turns?.forEach((t, i) => {
        if (!t.answer) err(`${tag} ${pk} turn ${i} answer 없음`);
        if (i === 0 && t.follow_up) err(`${tag} ${pk} 첫 턴에 follow_up`);
        if (i > 0 && !t.follow_up) err(`${tag} ${pk} turn ${i} follow_up 없음`);
      });
      // 말투 변형(선택): 원형과 같은 턴 수, 요약 필수. 판정·개념이 같은지는 백엔드 시드 테스트가 본다.
      (p.variants ?? []).forEach((v, vi) => {
        const vt = `${tag} ${pk} 변형 ${vi + 1}`;
        if (!v.summary) err(`${vt} summary`);
        if (v.turns?.length !== p.turns?.length) err(`${vt} turns 수가 원형과 다름`);
        v.turns?.forEach((t, i) => {
          if (!t.answer) err(`${vt} turn ${i} answer 없음`);
          if (i === 0 && t.follow_up) err(`${vt} 첫 턴에 follow_up`);
          if (i > 0 && !t.follow_up) err(`${vt} turn ${i} follow_up 없음`);
        });
      });
    }
    for (const s of subs) {
      const blocks = JSON.parse(fs.readFileSync(path.join(s.dir, "blocks.json"), "utf8"));
      const [ea, et] = EXPECT[folder][qi];
      const anc = resolve(blocks, q.anchor);
      const tap = resolve(blocks, { kind: undefined, ...q.tap.target });
      if (!anc) err(`${s.where} ${tag} 앵커 '${q.anchor.find}' 못 찾음`);
      else if (!anc.label.startsWith(ea)) err(`${s.where} ${tag} 앵커 → ${anc.label} (기대 ${ea})`);
      if (!tap) err(`${s.where} ${tag} 탭 '${q.tap.target.find}' 못 찾음`);
      else if (!tap.label.startsWith(et)) err(`${s.where} ${tag} 탭 → ${tap.label} (기대 ${et})`);
      if (s.where === "본 제출물" && anc && tap) console.log(`  ${tag}: 앵커 ${anc.label} / 탭 ${tap.label}`);
    }
  });
  if (goalsUsed.size !== demo.questions.length) err("질문들이 서로 다른 goal을 겨냥하지 않음");
  if (visual < 1) err("표·그림을 짚는 질문이 없음");
  if (demo.questions.length !== 3) err("질문이 3개가 아님");

  for (const s of subs) {
    const blocks = JSON.parse(fs.readFileSync(path.join(s.dir, "blocks.json"), "utf8"));
    const file = ["submission.pdf", "submission.png"].map((f) => path.join(s.dir, f)).find((f) => fs.existsSync(f));
    if (!file) err(`${s.where} submission 파일 없음`);
    else checkBlocks(s.where, blocks, file);
  }
}
console.log(errors ? `\n오류 ${errors}개` : "\n모두 통과");
process.exitCode = errors ? 1 : 0;
