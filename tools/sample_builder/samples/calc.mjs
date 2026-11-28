// 미적분학 Ⅰ — 음함수 미분 손풀이를 휴대폰으로 찍은 사진(1200×1600 PNG).
// 줄 노트 위 손글씨, 종이 그림자·조명·비네팅·잡음으로 사진처럼 만든다.
export const id = "calc-handwriting";
export const folder = "calc_handwriting";
export const format = "photo";

const FONTS = {
  pen: { family: "Nanum Pen Script", size: 50, letter: 0.2 },
  melody: { family: "Hi Melody", size: 40, letter: 0 },
  gamja: { family: "Gamja Flower", size: 38, letter: 0 },
};

export const variants = [
  { dir: null, name: "최윤호", sid: "2026104217", font: "pen", ink: "#1d2b63", red: "#c0392b", rot: -0.6, seed: 3, light: 112 },
  { dir: "01", name: "김나연", sid: "2026104033", font: "melody", ink: "#222226", red: "#d0453a", rot: 0.5, seed: 7, light: 70 },
  { dir: "02", name: "박건우", sid: "2026104382", font: "gamja", ink: "#23305a", red: "#b8402f", rot: -0.4, seed: 13, light: 140 },
  { dir: "03", name: "이채원", sid: "2026104150", font: "pen", ink: "#4a4a4f", red: "#9c3b33", rot: 0.5, seed: 21, light: 95, weak: true },
];

function rng(seed) {
  let s = seed >>> 0;
  return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 2 ** 32 - 0.5);
}

const fr = (a, b) => `<span class="fr"><span>${a}</span><span>${b}</span></span>`;
const D = fr("dy", "dx");

function lines(v) {
  const L = [
    { html: `양변을 x에 대해 미분 <span class="sm">(y는 x의 함수!)</span>`, text: "양변을 x에 대해 미분 (y는 x의 함수!)" },
    { html: `2x + (y + x·${D}) + 2y·${D} = 0`, text: "2x + (y + x·dy/dx) + 2y·dy/dx = 0" },
    { html: `x·${D} + 2y·${D} = −2x − y`, text: "x·dy/dx + 2y·dy/dx = -2x - y" },
    { html: `${D} (x + 2y) = −(2x + y)`, text: "dy/dx (x + 2y) = -(2x + y)" },
    { html: `∴ ${D} = − ${fr("2x + y", "x + 2y")}`, text: "∴ dy/dx = -(2x + y) / (x + 2y)" },
    { html: `(1, 2) 대입 : ${D} = − ${fr("2 + 2", "1 + 4")} = − ${fr("4", "5")}`, text: "(1, 2) 대입: dy/dx = -(2 + 2)/(1 + 4) = -4/5" },
    { html: `접선 : y − 2 = − ${fr("4", "5")} (x − 1)`, text: "접선: y - 2 = -4/5 (x - 1)" },
    v.weak
      ? { html: `y = − ${fr("4", "5")}x + ${fr("4", "5")} + 2 = − ${fr("4", "5")}x + ${fr("13", "5")}`, text: "y = -4/5 x + 4/5 + 2 = -4/5 x + 13/5" }
      : { html: `y = − ${fr("4", "5")}x + ${fr("4", "5")} + 2`, text: "y = -4/5 x + 4/5 + 2" },
  ];
  if (!v.weak) L.push({ html: `<span class="sm">(검산)</span> x = 1 → y = − ${fr("4", "5")} + ${fr("14", "5")} = 2 <span class="ok">✓</span>`, text: "(검산) x = 1 → y = -4/5 + 14/5 = 2 ✓" });
  return L;
}

// 손으로 그린 듯한 선: 점 사이를 잘게 나누고 흔든다.
function wobble(points, r, amp = 1.1) {
  const out = [];
  for (let i = 0; i < points.length - 1; i++) {
    const [x1, y1] = points[i], [x2, y2] = points[i + 1];
    const n = Math.max(1, Math.round(Math.hypot(x2 - x1, y2 - y1) / 14));
    for (let k = 0; k < n; k++) {
      const t = k / n;
      out.push([x1 + (x2 - x1) * t + r() * amp, y1 + (y2 - y1) * t + r() * amp]);
    }
  }
  out.push(points[points.length - 1]);
  return "M" + out.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" L");
}

function sketch(v, r) {
  const S = 40, W = 340, H = 340, cx = 170, cy = 175;
  const P = (x, y) => [cx + x * S, cy - y * S];
  const ell = [];
  for (let k = 0; k <= 72; k++) {
    const t = (k / 72) * 2 * Math.PI;
    const u = Math.sqrt(14 / 3) * Math.cos(t), w = Math.sqrt(14) * Math.sin(t);
    ell.push(P((u - w) / Math.SQRT2, (u + w) / Math.SQRT2));
  }
  const tan = [P(-1.3, 0.8 * 1.3 + 2.8), P(3.4, -0.8 * 3.4 + 2.8)];
  const [px, py] = P(1, 2);
  const ink = v.ink;
  const weak = v.weak;
  return `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">
    <g fill="none" stroke="${ink}" stroke-linecap="round" stroke-linejoin="round" opacity=".9">
      <path d="${wobble([[18, cy], [W - 14, cy]], r, 0.8)}" stroke-width="2.2"/>
      <path d="M${W - 26},${cy - 7} L${W - 14},${cy} L${W - 26},${cy + 7}" stroke-width="2.2"/>
      <path d="${wobble([[cx, H - 12], [cx, 14]], r, 0.8)}" stroke-width="2.2"/>
      <path d="M${cx - 7},26 L${cx},14 L${cx + 7},26" stroke-width="2.2"/>
      <path d="${wobble(ell, r, 1.4)}" stroke-width="2.6"/>
      <path d="${wobble(tan, r, 1)}" stroke="${v.red}" stroke-width="2.6"/>
      <path d="${wobble([[px, py], [px, cy]], r, 0.6)}" stroke-width="1.4" stroke-dasharray="5 6"/>
      <path d="${wobble([[px, py], [cx, py]], r, 0.6)}" stroke-width="1.4" stroke-dasharray="5 6"/>
    </g>
    <circle cx="${px}" cy="${py}" r="5" fill="${ink}"/>
    <g font-family="${FONTS[v.font].family}" fill="${ink}" font-size="${Math.round(FONTS[v.font].size * 0.66)}">
      <text x="${W - 22}" y="${cy + 30}">x</text><text x="${cx + 12}" y="30">y</text>
      <text x="${px + 10}" y="${py - 10}">(1, 2)</text>
      <text x="${cx - 18}" y="${cy + 26}">O</text>
      ${weak ? "" : `<text x="${px - 4}" y="${cy + 28}">1</text><text x="${cx - 20}" y="${py + 8}">2</text>
      <text x="${P(1.05, 0)[0]}" y="${P(0, -1.3)[1]}" fill="${v.red}" text-anchor="middle">기울기 −4/5</text>
      <text x="${P(-4.1, 0)[0]}" y="${P(0, -3.6)[1]}">x²+xy+y²=7</text>`}
    </g>
  </svg>`;
}

const NOISE = `url("data:image/svg+xml;utf8,${encodeURIComponent(`<svg xmlns='http://www.w3.org/2000/svg' width='300' height='300'><filter id='n'><feTurbulence type='fractalNoise' baseFrequency='.9' numOctaves='2' stitchTiles='stitch'/><feColorMatrix values='0 0 0 0 0.5  0 0 0 0 0.45  0 0 0 0 0.4  0 0 0 .55 0'/></filter><rect width='300' height='300' filter='url(%23n)'/></svg>`)}")`;

export function html(v) {
  const f = FONTS[v.font];
  const r = rng(v.seed);
  const PITCH = 66, FIRST = 200, MARGIN = 118;
  const ruleY = (i) => FIRST + i * PITCH; // 노트 줄(종이 좌표)
  const L = lines(v);

  // 종이 위 배치: 머리말(줄 0), 문제(줄 1~2), 풀이(줄 4~), 답·그래프는 아래
  const at = (row, x, inner, attrs, extra = "") =>
    `<div class="ln" style="top:${ruleY(row) - 54}px;left:${x}px;transform:rotate(${(r() * 0.5).toFixed(2)}deg);${extra}" ${attrs}>${inner}</div>`;

  const head = at(0, MARGIN + 18, `11/24 &nbsp;미적분학 과제 #9`, `data-kind="handwriting" data-label="머리말 · 과제 이름" data-text="11/24 미적분학 과제 #9"`) +
    at(0, 690, `${v.sid} ${v.name}`, `data-kind="handwriting" data-label="머리말 · 학번과 이름" data-text="${v.sid} ${v.name}"`);
  const prob = `<div class="ln prob" style="top:${ruleY(1) - 50}px;left:${MARGIN + 18}px;width:840px" data-kind="handwriting" data-label="문제" data-text="3. 곡선 x² + xy + y² = 7 위의 점 (1, 2)에서의 접선의 방정식을 구하여라.">3. 곡선 x² + xy + y² = 7 위의 점 (1, 2)에서의<br>&nbsp;&nbsp;&nbsp;&nbsp;접선의 방정식을 구하여라.</div>`;
  const sol = L.map((ln, i) =>
    at(4 + i, MARGIN + 34 + (i === 0 ? 0 : 22) + Math.round(r() * 14), ln.html, `data-kind="handwriting" data-label="풀이 ${i + 1}번째 줄" data-text="${ln.text}"`),
  ).join("");
  const note = `<div class="ln note" style="top:${ruleY(4) + 8}px;left:800px;transform:rotate(-4deg)" data-kind="handwriting" data-label="풀이 메모 · 곱의 미분" data-text="곱의 미분! (xy)' = y + x·y'">${v.weak ? "곱의 미분" : "곱의 미분!<br>(xy)' = y + x·y'"}</div>`;
  const ans = `<div class="ln ans" style="top:${ruleY(4 + L.length) + 30}px;left:${MARGIN + 40}px" data-kind="handwriting" data-label="최종 답" data-text="답: y = -4/5 x + ${v.weak ? "13" : "14"}/5">답 : y = − ${fr("4", "5")}x + ${fr(v.weak ? "13" : "14", "5")}</div>`;
  const fig = `<div class="fig" style="top:${ruleY(4 + L.length) + 4}px;left:690px" data-kind="figure" data-label="그래프 스케치" data-text="그래프 스케치: 곡선 x²+xy+y²=7과 점 (1, 2)에서의 접선">${sketch(v, r)}</div>`;

  const css = `
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: #222; }
.page { position: relative; width: 1200px; height: 1600px; overflow: hidden;
  background: radial-gradient(ellipse at 30% 20%, #7a6d60 0%, #5a5047 45%, #3b352f 100%); }
.page::before { content: ""; position: absolute; inset: 0; background-image: ${NOISE}; opacity: .55; mix-blend-mode: multiply; }
.paper { position: absolute; left: 62px; top: 58px; width: 1080px; height: 1490px; transform: rotate(${v.rot}deg);
  background: #f6f1e4; box-shadow: 0 22px 46px rgba(0,0,0,.5), 0 2px 6px rgba(0,0,0,.35);
  background-image:
    linear-gradient(to right, transparent ${MARGIN - 2}px, rgba(214,92,92,.55) ${MARGIN - 2}px, rgba(214,92,92,.55) ${MARGIN}px, transparent ${MARGIN}px),
    repeating-linear-gradient(to bottom, transparent 0, transparent ${PITCH - 1.6}px, rgba(110,150,200,.42) ${PITCH - 1.6}px, rgba(110,150,200,.42) ${PITCH}px);
  background-position: 0 0, 0 ${FIRST - PITCH + 1}px; }
.paper .holes { position: absolute; left: 30px; top: 90px; bottom: 90px; width: 20px;
  background: radial-gradient(circle, #4a423a 7px, transparent 8px) 0 0/20px 140px repeat-y; opacity: .85; }
.paper::after { content: ""; position: absolute; inset: 0; pointer-events: none;
  background: linear-gradient(${v.light}deg, rgba(255,255,255,.22) 0%, rgba(255,255,255,0) 40%, rgba(60,45,30,.10) 75%, rgba(40,30,20,.22) 100%); }
.ln { position: absolute; white-space: nowrap; font-family: "${f.family}"; font-size: ${f.size}px; line-height: 58px; height: 58px;
  color: ${v.ink}; letter-spacing: ${f.letter}px; transform-origin: left center; }
.ln .sm { font-size: 0.72em; opacity: .9; }
.ln .ok { color: ${v.red}; }
.prob { white-space: normal; line-height: ${PITCH}px; height: auto; }
.fr { display: inline-flex; flex-direction: column; vertical-align: middle; text-align: center; font-size: .6em; line-height: 1.0; margin: 0 3px; }
.fr > span:first-child { border-bottom: 2px solid currentColor; padding: 0 3px 1px; }
.fr > span:last-child { padding-top: 1px; }
.note { color: ${v.red}; font-size: ${Math.round(f.size * 0.78)}px; line-height: 1.15; height: auto; border: 2px solid ${v.red}; border-radius: 22px 30px 26px 18px; padding: 6px 14px; }
.ans { height: auto; line-height: 1.2; border: 3px solid ${v.ink}; border-radius: 6px 10px 8px 12px; padding: 8px 20px 10px; transform: rotate(-0.8deg); }
.fig { position: absolute; }
.vignette { position: absolute; inset: 0; pointer-events: none;
  background: radial-gradient(ellipse at 48% 42%, rgba(0,0,0,0) 52%, rgba(0,0,0,.36) 100%); }
.blur { position: absolute; inset: 0; backdrop-filter: blur(0.35px); pointer-events: none; }
`;
  const body = `<section class="page">
  <div class="paper" data-overflow-ok>
    <div class="holes"></div>
    ${head}${prob}${sol}${note}${ans}${fig}
  </div>
  <div class="blur"></div><div class="vignette"></div>
</section>`;
  return `<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>손풀이 ${v.name}</title>
<link href="https://fonts.googleapis.com/css?family=Hi+Melody|Gamja+Flower&display=block" rel="stylesheet">
<style>${css}</style></head><body>${body}</body></html>`;
}
