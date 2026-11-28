// HTML 한 벌을 쪽 제출물(PDF 또는 사진 PNG)과 blocks.json으로 바꾼다.
//
// 규칙
// - 쪽은 `.page` 요소 하나. A4는 210mm×297mm, 슬라이드는 1280×720px, 사진은 1200×1600px.
// - 블록은 `[data-kind]` 요소. `data-label`의 `{p}`는 쪽 번호, `{ord}`는 그 쪽 안에서
//   `data-para`가 붙은 문단의 순서(첫째, 둘째…)로 바뀐다.
// - 블록 글자는 `data-text`가 있으면 그것, 없으면 요소의 글자(표는 칸을 " | ", 줄을 "\n"으로 잇는다).
import { chromium } from "playwright-core";
import fs from "node:fs";
import path from "node:path";

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";

export const FORMATS = {
  a4: { cssW: 793.7, cssH: 1122.5, ptW: 595.3, ptH: 841.9, pdf: { width: "210mm", height: "297mm" } },
  slide: { cssW: 1280, cssH: 720, ptW: 960, ptH: 540, pdf: { width: "1280px", height: "720px" } },
  photo: { cssW: 1200, cssH: 1600, ptW: 1200, ptH: 1600 },
};

let browserPromise;
export function browser() {
  browserPromise ??= chromium.launch({ executablePath: CHROME, headless: true });
  return browserPromise;
}
export async function closeBrowser() {
  if (browserPromise) await (await browserPromise).close();
  browserPromise = undefined;
}

const ORD = ["첫째", "둘째", "셋째", "넷째", "다섯째", "여섯째", "일곱째", "여덟째", "아홉째", "열째", "열한째", "열두째"];

function extractInPage(ORD) {
  const clean = (s) => s.replace(/[ \t ]+/g, " ").replace(/\s*\n\s*/g, "\n").trim();
  const tableText = (el) => {
    const rows = [...el.querySelectorAll("tr")].map((tr) =>
      [...tr.children].map((c) => clean(c.innerText).replace(/\n/g, " ")).join(" | "),
    );
    const cap = el.querySelector("caption, .cap");
    return [cap ? clean(cap.innerText) : null, ...rows].filter(Boolean).join("\n");
  };
  const out = [];
  const problems = [];
  [...document.querySelectorAll(".page")].forEach((pageEl, i) => {
    const p = i + 1;
    const pr = pageEl.getBoundingClientRect();
    // 넘침 검사: 쪽 안의 모든 요소가 쪽 상자 안에 있어야 한다.
    for (const el of pageEl.querySelectorAll("*")) {
      if (el.closest("[data-overflow-ok]")) continue;
      const r = el.getBoundingClientRect();
      if (r.width === 0 && r.height === 0) continue;
      if (r.bottom > pr.bottom + 0.5 || r.right > pr.right + 0.5) {
        problems.push(`쪽 ${p} 넘침: <${el.tagName.toLowerCase()} class="${el.className}"> bottom=${(r.bottom - pr.top).toFixed(1)}`);
        break;
      }
    }
    let ord = 0;
    const blocks = [...pageEl.querySelectorAll("[data-kind]")].map((el, j) => {
      const r = el.getBoundingClientRect();
      if (el.hasAttribute("data-para")) ord += 1;
      const label = (el.dataset.label || `{p}쪽 블록 ${j + 1}`)
        .replaceAll("{p}", String(p))
        .replaceAll("{ord}", ORD[ord - 1] ?? `${ord}번째`);
      const kind = el.dataset.kind;
      const text =
        el.dataset.text != null ? el.dataset.text : el.tagName === "TABLE" || el.querySelector("table") ? tableText(el) : clean(el.innerText);
      const q = (v) => Math.round(v * 10000) / 10000;
      return {
        block: j + 1,
        kind,
        box: [
          q((r.left - pr.left) / pr.width),
          q((r.top - pr.top) / pr.height),
          q((r.right - pr.left) / pr.width),
          q((r.bottom - pr.top) / pr.height),
        ],
        text,
        label,
      };
    });
    out.push({ page: p, blocks });
  });
  return { pages: out, problems };
}

/**
 * @param {object} o
 * @param {string} o.html 문서 전체 HTML
 * @param {"a4"|"slide"|"photo"} o.format
 * @param {string} o.outDir submission과 blocks.json을 둘 폴더
 * @param {string} [o.previewPrefix] 상자를 그린 미리보기 PNG 경로 접두사
 */
export async function renderSubmission({ html, format, outDir, previewPrefix }) {
  const f = FORMATS[format];
  const b = await browser();
  const ctx = await b.newContext({
    viewport: { width: Math.ceil(f.cssW) + 40, height: Math.ceil(f.cssH) + 40 },
    deviceScaleFactor: 1,
  });
  const page = await ctx.newPage();
  await page.setContent(html, { waitUntil: "networkidle" });
  await page.evaluate(() => document.fonts.ready);
  if (format !== "photo") await page.emulateMedia({ media: "print" });
  await page.waitForTimeout(150);

  const { pages, problems } = await page.evaluate(extractInPage, ORD);
  for (const pg of pages) {
    pg.width = f.ptW;
    pg.height = f.ptH;
  }
  fs.mkdirSync(outDir, { recursive: true });
  const blocksJson = { pages: pages.map(({ page, width, height, blocks }) => ({ page, width, height, blocks })) };
  fs.writeFileSync(path.join(outDir, "blocks.json"), JSON.stringify(blocksJson, null, 2) + "\n");

  if (format === "photo") {
    await page.locator(".page").first().screenshot({ path: path.join(outDir, "submission.png") });
  } else {
    await page.pdf({ path: path.join(outDir, "submission.pdf"), ...f.pdf, printBackground: true, margin: { top: 0, right: 0, bottom: 0, left: 0 } });
  }

  if (previewPrefix) {
    fs.mkdirSync(path.dirname(previewPrefix), { recursive: true });
    await page.emulateMedia({ media: "screen" });
    await page.evaluate(() => {
      for (const pageEl of document.querySelectorAll(".page")) {
        pageEl.style.position ||= "relative";
        const pr = pageEl.getBoundingClientRect();
        [...pageEl.querySelectorAll("[data-kind]")].forEach((el, j) => {
          const r = el.getBoundingClientRect();
          const d = document.createElement("div");
          const color = { text: "#2b6cb0", table: "#c05621", figure: "#2f855a", handwriting: "#b83280" }[el.dataset.kind];
          Object.assign(d.style, {
            position: "absolute", left: `${r.left - pr.left}px`, top: `${r.top - pr.top}px`,
            width: `${r.width}px`, height: `${r.height}px`, outline: `1.5px solid ${color}`,
            background: `${color}14`, pointerEvents: "none", zIndex: 99,
            font: "bold 11px sans-serif", color, textAlign: "right",
          });
          d.textContent = String(j + 1);
          pageEl.appendChild(d);
        });
      }
    });
    const els = await page.locator(".page").all();
    for (let i = 0; i < els.length; i++) await els[i].screenshot({ path: `${previewPrefix}-boxes-p${i + 1}.png` });
  }
  await ctx.close();
  return { pages: blocksJson.pages, problems };
}
