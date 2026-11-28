// 한글(HWP)로 쓴 대학 보고서처럼 보이는 A4 쪽 공용 스타일과 도우미.
// 정적(TrueType) 글꼴만 쓴다. 가변 글꼴(Noto KR 웹폰트, Apple SD Gothic Neo)은 Chrome PDF에서
// Type 3로 박혀 파일이 커지고 글자 추출이 불안정하다. 나눔 글꼴은 macOS 기본 제공(자산 글꼴).
export const FONT_LINKS = "";

export const REPORT_CSS = `
@page { size: 210mm 297mm; margin: 0; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: #fff; }
body { -webkit-print-color-adjust: exact; print-color-adjust: exact; color: #111; }
.page {
  position: relative; width: 210mm; height: 297mm; overflow: hidden;
  padding: 19mm 19mm 17mm 21mm; page-break-after: always; break-after: page;
  font-family: "Nanum Myeongjo", "AppleMyungjo", serif; font-size: 13.7px; line-height: 1.72;
  letter-spacing: -0.15px; word-break: keep-all;
}
.page:last-child { page-break-after: auto; break-after: auto; }
.runhead { position: absolute; top: 9mm; left: 21mm; right: 19mm; display: flex; justify-content: space-between;
  font: 9.5px/1 "Nanum Gothic", sans-serif; color: #777; border-bottom: 0.6px solid #bbb; padding-bottom: 4px; }
.folio { position: absolute; bottom: 8mm; left: 0; right: 0; text-align: center; font: 10px "Nanum Myeongjo", serif; color: #444; }
h1.title { font: 700 21px/1.35 "Nanum Gothic", sans-serif; text-align: center; margin: 2px 0 4px; letter-spacing: -0.6px; }
.subtitle { text-align: center; font: 500 13.5px "Nanum Gothic", sans-serif; color: #333; margin: 0 0 12px; }
h2 { font: 700 14.6px/1.4 "Nanum Gothic", sans-serif; margin: 15px 0 6px; letter-spacing: -0.4px; }
h3 { font: 700 13.2px/1.4 "Nanum Gothic", sans-serif; margin: 10px 0 4px; letter-spacing: -0.3px; }
p { margin: 0 0 6px; text-align: justify; text-indent: 1em; }
p.noindent { text-indent: 0; }
.tbl { margin: 4px 0 9px; }
.tbl .cap { font: 700 11.6px/1.4 "Nanum Gothic", sans-serif; margin: 0 0 4px; text-align: left; }
.tbl .cap span { font-weight: 400; color: #444; }
table { border-collapse: collapse; width: 100%; font: 11.9px/1.55 "Nanum Gothic", sans-serif; letter-spacing: -0.25px; }
th, td { border: 0.8px solid #333; padding: 4px 6px; vertical-align: middle; }
th { background: #e7ebf0; font-weight: 700; text-align: center; }
td.c { text-align: center; }
td.k { background: #f6f7f9; text-align: center; font-weight: 700; white-space: nowrap; }
.note { font: 10.4px/1.5 "Nanum Gothic", sans-serif; color: #444; margin-top: 3px; }
.meta { width: 100%; margin: 0 0 10px; }
.meta table { font-size: 11px; }
.meta td { padding: 3px 7px; }
.meta td.k { width: 15%; }
.refs { font-size: 11.2px; line-height: 1.6; }
.refs div { padding-left: 2.2em; text-indent: -2.2em; }
figure { margin: 4px 0 10px; }
figcaption { font: 11.4px/1.45 "Nanum Gothic", sans-serif; text-align: center; margin-top: 3px; }
figcaption b { font-weight: 700; }
.calc { border: 0.8px solid #555; padding: 8px 12px; margin: 4px 0 10px; font-size: 12.6px; line-height: 1.75; }
.calc .row { display: flex; gap: 10px; }
.calc .row .lhs { min-width: 9.5em; color: #222; }
.mark { font-weight: 700; }
`;

export function doc({ title, css = "", body, links = FONT_LINKS }) {
  return `<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>${title}</title>${links}
<style>${REPORT_CSS}${css}</style></head><body>${body}</body></html>`;
}

/** 표 블록 하나. rows는 [[셀...]...], 머리 행은 head. */
export function table({ label, cap, sub = "", head, rows, colgroup = "", note = "", cls = "" }) {
  const th = head ? `<tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr>` : "";
  const tr = rows
    .map((r) => `<tr>${r.map((c, i) => (typeof c === "object" && c !== null ? `<td class="${c.cls ?? ""}"${c.rs ? ` rowspan="${c.rs}"` : ""}>${c.t}</td>` : `<td${i === 0 ? ' class="k"' : ""}>${c}</td>`)).join("")}</tr>`)
    .join("");
  return `<div class="tbl ${cls}" data-kind="table" data-label="${label}">
  ${cap ? `<div class="cap">${cap}${sub ? ` <span>${sub}</span>` : ""}</div>` : ""}
  <table>${colgroup}${th}${tr}</table>${note ? `<div class="note">${note}</div>` : ""}</div>`;
}

export const para = (text, label, cls = "") => `<p class="${cls}" data-kind="text" data-para data-label="${label}">${text}</p>`;
export const heading = (tag, text, label) => `<${tag} data-kind="text" data-label="${label}">${text}</${tag}>`;
