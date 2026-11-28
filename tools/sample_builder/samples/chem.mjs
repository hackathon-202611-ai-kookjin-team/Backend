// 일반화학실험 Ⅱ — 식초 속 아세트산의 정량(pH 적정 곡선) 결과 보고서 (A4 3쪽)
// 학생(조)마다 측정값이 조금씩 다르다. 측정값은 실제 화학 평형식으로 계산하고 작은 잡음을 더했다.
import { doc, table, para, heading } from "../lib/report.mjs";

export const id = "chem-lab";
export const folder = "chem_lab";
export const format = "a4";

const CB = 0.1; // NaOH 라벨 농도 (M)
const V_SAMPLE = 25.0; // 희석 시료 (mL)
const V_WATER = 25.0; // 전극을 잠기게 더한 증류수 (mL)
const KW = 1e-14;

// 전하 균형으로 pH를 푼다: [H+] + [Na+] = [OH-] + [A-]
function phAt(vb, veq, pKa) {
  const na = (CB * vb) / (V_SAMPLE + V_WATER + vb);
  const ct = (CB * veq) / (V_SAMPLE + V_WATER + vb);
  const Ka = 10 ** -pKa;
  let lo = 0, hi = 14;
  for (let i = 0; i < 80; i++) {
    const ph = (lo + hi) / 2;
    const h = 10 ** -ph;
    const f = h + na - KW / h - (ct * Ka) / (Ka + h);
    if (f > 0) lo = ph; else hi = ph;
  }
  return (lo + hi) / 2;
}

// 결정적 잡음(시드 고정)
function rng(seed) {
  let s = seed >>> 0;
  return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 2 ** 32 - 0.5);
}

const VOLS = [0, 2, 4, 6, 8, 10, 12, 13, 14, 16, 18, 20, 22, 24, 25, 25.5, 26, 26.5, 27, 27.5, 28, 30, 32, 34];

function measure(v) {
  const r = rng(v.seed);
  return VOLS.map((vb) => {
    const ph = phAt(vb, v.veq, v.pKa) + r() * 0.06;
    return [vb, Math.round(ph * 100) / 100];
  });
}

const fmtV = (x) => (Number.isInteger(x) ? x.toFixed(1) : String(x));

// ── 그래프 ────────────────────────────────────────────────
function curvePath(pts) {
  // Catmull-Rom → 베지어
  let d = `M${pts[0][0]},${pts[0][1]}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] ?? pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] ?? p2;
    const t = 0.16;
    const c1 = [p1[0] + (p2[0] - p0[0]) * t, p1[1] + (p2[1] - p0[1]) * t];
    const c2 = [p2[0] - (p3[0] - p1[0]) * t, p2[1] - (p3[1] - p1[1]) * t];
    d += ` C${c1[0].toFixed(1)},${c1[1].toFixed(1)} ${c2[0].toFixed(1)},${c2[1].toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
  }
  return d;
}

function titrationSvg(data, v) {
  const W = 600, H = 330, L = 52, R = 18, T = 14, B = 44;
  const x = (mL) => L + (mL / 36) * (W - L - R);
  const y = (ph) => T + (1 - ph / 14) * (H - T - B);
  const grid = [];
  for (let mL = 0; mL <= 36; mL += 4) grid.push(`<line x1="${x(mL)}" y1="${T}" x2="${x(mL)}" y2="${H - B}" class="g"/><text x="${x(mL)}" y="${H - B + 16}" class="tk" text-anchor="middle">${mL}</text>`);
  for (let ph = 0; ph <= 14; ph += 2) grid.push(`<line x1="${L}" y1="${y(ph)}" x2="${W - R}" y2="${y(ph)}" class="g"/><text x="${L - 7}" y="${y(ph) + 4}" class="tk" text-anchor="end">${ph}</text>`);
  // 매끈한 추세선은 이론식(측정 pKa)으로 촘촘히
  const smooth = [];
  for (let mL = 0; mL <= 34; mL += 0.25) smooth.push([x(mL), y(phAt(mL, v.veq, v.pKa))]);
  const eqPh = phAt(v.veq, v.veq, v.pKa);
  const halfV = v.veq / 2, halfPh = phAt(halfV, v.veq, v.pKa);
  const pts = data.map(([mL, ph]) => `<circle cx="${x(mL).toFixed(1)}" cy="${y(ph).toFixed(1)}" r="3.3" class="pt"/>`).join("");
  return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" xmlns="http://www.w3.org/2000/svg" font-family="Nanum Gothic, sans-serif">
  <style>.g{stroke:#e3e3e3;stroke-width:1}.tk{font-size:11px;fill:#333}.ax{stroke:#222;stroke-width:1.2}.pt{fill:#fff;stroke:#1d3f8f;stroke-width:1.6}.ln{fill:none;stroke:#1d3f8f;stroke-width:1.5}.dash{stroke:#b4232c;stroke-width:1.1;stroke-dasharray:4 3}.lab{font-size:11.5px;fill:#b4232c}.lab2{font-size:11.5px;fill:#2a6b2f}.dash2{stroke:#2a6b2f;stroke-width:1.1;stroke-dasharray:4 3}</style>
  ${grid.join("")}
  <line x1="${L}" y1="${H - B}" x2="${W - R}" y2="${H - B}" class="ax"/><line x1="${L}" y1="${T}" x2="${L}" y2="${H - B}" class="ax"/>
  <path d="${curvePath(smooth)}" class="ln"/>
  ${pts}
  <line x1="${x(v.veq)}" y1="${y(eqPh)}" x2="${x(v.veq)}" y2="${H - B}" class="dash"/>
  <line x1="${L}" y1="${y(eqPh)}" x2="${x(v.veq)}" y2="${y(eqPh)}" class="dash"/>
  <circle cx="${x(v.veq)}" cy="${y(eqPh)}" r="4.2" fill="#b4232c"/>
  <text x="${x(v.veq) + 9}" y="${y(eqPh) + 18}" class="lab">당량점 (${v.veq.toFixed(2)} mL, pH ${eqPh.toFixed(1)})</text>
  <line x1="${x(halfV)}" y1="${y(halfPh)}" x2="${x(halfV)}" y2="${H - B}" class="dash2"/>
  <line x1="${L}" y1="${y(halfPh)}" x2="${x(halfV)}" y2="${y(halfPh)}" class="dash2"/>
  <circle cx="${x(halfV)}" cy="${y(halfPh)}" r="4.2" fill="#2a6b2f"/>
  <text x="${x(halfV) - 6}" y="${y(halfPh) - 10}" class="lab2" text-anchor="middle">반당량점 (${halfV.toFixed(2)} mL, pH ${halfPh.toFixed(2)})</text>
  <text x="${(L + W - R) / 2}" y="${H - 8}" font-size="12" text-anchor="middle">NaOH 적가 부피 (mL)</text>
  <text x="14" y="${(T + H - B) / 2}" font-size="12" text-anchor="middle" transform="rotate(-90 14 ${(T + H - B) / 2})">pH</text>
</svg>`;
}

function derivSvg(data, v) {
  const W = 330, H = 212, L = 44, R = 10, T = 12, B = 38;
  const d = [];
  for (let i = 0; i < data.length - 1; i++) {
    const [v1, p1] = data[i], [v2, p2] = data[i + 1];
    if (v1 < 20) continue;
    d.push([(v1 + v2) / 2, (p2 - p1) / (v2 - v1)]);
  }
  const ymax = Math.ceil(Math.max(...d.map((q) => q[1])) + 0.5);
  const x = (mL) => L + ((mL - 20) / 14) * (W - L - R);
  const y = (val) => T + (1 - val / ymax) * (H - T - B);
  const g = [];
  for (let mL = 20; mL <= 34; mL += 2) g.push(`<line x1="${x(mL)}" y1="${T}" x2="${x(mL)}" y2="${H - B}" class="g"/><text x="${x(mL)}" y="${H - B + 14}" class="tk" text-anchor="middle">${mL}</text>`);
  const step = ymax > 6 ? 2 : 1;
  for (let k = 0; k <= ymax; k += step) g.push(`<line x1="${L}" y1="${y(k)}" x2="${W - R}" y2="${y(k)}" class="g"/><text x="${L - 6}" y="${y(k) + 4}" class="tk" text-anchor="end">${k}</text>`);
  const peak = d.reduce((a, b) => (b[1] > a[1] ? b : a));
  const poly = d.map(([a, b]) => `${x(a).toFixed(1)},${y(b).toFixed(1)}`).join(" ");
  return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" xmlns="http://www.w3.org/2000/svg" font-family="Nanum Gothic, sans-serif">
  <style>.g{stroke:#e6e6e6}.tk{font-size:10.5px;fill:#333}.ax{stroke:#222;stroke-width:1.1}</style>
  ${g.join("")}
  <line x1="${L}" y1="${H - B}" x2="${W - R}" y2="${H - B}" class="ax"/><line x1="${L}" y1="${T}" x2="${L}" y2="${H - B}" class="ax"/>
  <polyline points="${poly}" fill="none" stroke="#555" stroke-width="1.3"/>
  ${d.map(([a, b]) => `<rect x="${(x(a) - 2.8).toFixed(1)}" y="${(y(b) - 2.8).toFixed(1)}" width="5.6" height="5.6" fill="#555"/>`).join("")}
  <text x="${x(peak[0]) + 8}" y="${y(peak[1]) + 4}" font-size="11" fill="#b4232c">최대 ${peak[1].toFixed(1)}</text>
  <text x="${(L + W - R) / 2}" y="${H - 6}" font-size="11" text-anchor="middle">NaOH 부피 (mL, 구간 중앙)</text>
  <text x="12" y="${(T + H - B) / 2}" font-size="11" text-anchor="middle" transform="rotate(-90 12 ${(T + H - B) / 2})">ΔpH/ΔV</text>
</svg>`;
}

// ── 계산 ────────────────────────────────────────────────
function calc(v) {
  const mol = (CB * v.veq) / 1000;
  const cDil = mol / (V_SAMPLE / 1000);
  const c = cDil * 10;
  const pct = (c * 60.05) / 10;
  const err = ((pct - 6.0) / 6.0) * 100;
  return { mol, cDil, c, pct: Math.round(pct * 100) / 100, err };
}
const sci = (m) => `${(m * 1000).toFixed(3)} × 10<sup>−3</sup>`;

// ── 글 ────────────────────────────────────────────────
const PURPOSE = [
  `시판 양조식초를 0.1000 M 수산화나트륨(NaOH) 표준 용액으로 적정하면서 pH 변화를 측정하여 적정 곡선을 얻고, 당량점에서 식초 속 아세트산의 농도와 산도(w/v %)를 구한다. 또한 반당량점의 pH로부터 아세트산의 산 해리 상수(pK<sub>a</sub>)를 구하여 문헌값과 비교한다.`,
  `pH 미터로 약산(아세트산)-강염기(NaOH) 적정 곡선을 직접 그려 보고, 당량점 부피로부터 식초의 산도를 정량한다. 반당량점에서 pH = pK<sub>a</sub>가 되는 것을 이용해 아세트산의 pK<sub>a</sub>도 구한다.`,
];
const THEORY = [
  `아세트산은 물에서 일부만 이온화하는 약산이며, NaOH와 1 : 1로 반응한다(CH<sub>3</sub>COOH + NaOH → CH<sub>3</sub>COONa + H<sub>2</sub>O). 당량점에서는 용액에 아세트산 이온(CH<sub>3</sub>COO<sup>−</sup>)만 남는데, 이 짝염기가 물과 반응해 OH<sup>−</sup>를 내므로 당량점의 pH는 7보다 높다. 당량점 전 구간에서는 아세트산과 아세트산 이온이 함께 있는 완충 용액이 되어 pH가 완만하게 변하며, 헨더슨-하셀바흐 식 pH = pK<sub>a</sub> + log([CH<sub>3</sub>COO<sup>−</sup>]/[CH<sub>3</sub>COOH])을 따른다. 반당량점에서는 두 농도가 같아 pH = pK<sub>a</sub>이다.`,
  `약산인 아세트산을 강염기 NaOH로 적정하면 처음에는 완충 작용 때문에 pH가 천천히 오르다가 당량점 부근에서 급격히 상승한다. 당량점에서 생성된 아세트산 이온은 가수분해하여 용액을 약한 염기성으로 만들기 때문에, 강산-강염기 적정과 달리 당량점의 pH가 7보다 크다. 헨더슨-하셀바흐 식 pH = pK<sub>a</sub> + log([A<sup>−</sup>]/[HA])에 따라 [A<sup>−</sup>] = [HA]인 반당량점에서 pH = pK<sub>a</sub>가 성립한다.`,
];
const METHOD = `<ol class="steps">
<li>식초 10.00 mL를 홀 피펫으로 취해 100 mL 부피 플라스크에 넣고 표선까지 증류수로 희석하였다.</li>
<li>희석액 25.00 mL를 250 mL 비커에 옮기고, pH 전극이 잠기도록 증류수 25 mL를 더한 뒤 페놀프탈레인 2방울을 넣었다.</li>
<li>pH 미터를 pH 4.01, 7.00, 10.01 완충 용액으로 보정하였다.</li>
<li>조교가 준비한 0.1000 M NaOH 용액(라벨 농도, 당일 표정하지 않음)을 뷰렛으로 2 mL씩 넣고, 24~28 mL 구간에서는 0.5 mL씩 넣으며 저어 준 뒤 pH를 기록하였다.</li>
<li>34 mL까지 적가한 후, 부피-pH 그래프와 ΔpH/ΔV 그래프에서 당량점을 정하였다.</li>
</ol>`;

const READ = [
  (v, eqPh, halfPh) => `그림 1에서 0~22 mL 구간은 pH가 완만하게 오르는 완충 구간이고, 24~28 mL 구간에서 pH가 약 6에서 10 이상으로 급격히 뛰었다. 이 구간의 ΔpH/ΔV가 가장 큰 지점(그림 2)을 당량점으로 보아 당량점 부피를 <b>${v.veq.toFixed(2)} mL</b>로 정하였고, 이때 pH는 ${eqPh.toFixed(1)}였다. 페놀프탈레인은 ${(v.veq + 0.1).toFixed(1)} mL 부근에서 엷은 분홍색으로 바뀌어 그래프와 잘 맞았다. 반당량점(${(v.veq / 2).toFixed(2)} mL)의 pH는 ${halfPh.toFixed(2)}로 읽었다.`,
  (v, eqPh, halfPh) => `적정 곡선(그림 1)은 처음에 완만하다가 24 mL를 지나며 급격히 상승하는 전형적인 약산-강염기 적정 곡선의 모양을 보였다. 1차 미분 그래프(그림 2)에서 ΔpH/ΔV가 최대인 구간으로부터 당량점 부피 <b>${v.veq.toFixed(2)} mL</b>(pH ${eqPh.toFixed(1)})를 얻었고, 그 절반 부피에서 pH ${halfPh.toFixed(2)}를 읽어 pK<sub>a</sub>로 사용하였다.`,
  (v, eqPh) => `그래프에서 pH가 크게 바뀌는 곳을 당량점으로 하였다. 당량점은 <b>${v.veq.toFixed(2)} mL</b>, pH는 ${eqPh.toFixed(1)}였다.`,
];

const DISC = {
  eq: [
    (v, eqPh) => `<b>당량점의 pH.</b> 당량점 pH가 ${eqPh.toFixed(1)}로 7보다 높게 나온 것은 이론과 일치한다. 아세트산이 모두 중화되면 아세트산 이온이 남고, 이 이온이 물에서 H<sup>+</sup>를 받아 OH<sup>−</sup>를 만들기 때문이다. 같은 이유로 변색 범위가 pH 8.2~10인 페놀프탈레인이 이 적정의 지시약으로 알맞고, 실제로 그래프의 당량점과 변색 지점의 차이가 0.1 mL 이내였다.`,
    (v, eqPh) => `<b>당량점 pH가 7이 아닌 이유.</b> 약산을 강염기로 적정하면 당량점에서 짝염기(CH<sub>3</sub>COO<sup>−</sup>)가 가수분해하여 OH<sup>−</sup>가 생기므로 pH가 7보다 크다. 이번 실험의 당량점 pH ${eqPh.toFixed(1)}도 이와 같았으며, 그래서 메틸오렌지가 아니라 페놀프탈레인을 지시약으로 쓴 것이 적절했다.`,
    (v, eqPh) => `당량점의 pH는 ${eqPh.toFixed(1)}로 염기성이었다. 아세트산이 약산이기 때문이다.`,
  ],
  pka: [
    (v, halfPh) => `<b>pK<sub>a</sub>.</b> 반당량점에서 구한 pK<sub>a</sub>는 ${halfPh.toFixed(2)}로 문헌값 4.76(25 ℃)과 ${Math.abs(4.76 - halfPh).toFixed(2)}만큼 차이가 났다. 시료에 증류수를 더해 이온 세기가 문헌 조건과 달랐고, 실험실 온도가 약 21 ℃였으며, pH 미터 보정 오차(±0.02)도 영향을 주었을 것으로 생각한다.`,
    (v, halfPh) => `<b>pK<sub>a</sub> 비교.</b> 실험값 ${halfPh.toFixed(2)}는 문헌값 4.76과 비슷하였다. 반당량점 부피 자체가 당량점 부피에서 나오므로, 당량점을 잘못 정하면 pK<sub>a</sub>도 함께 틀어진다는 점을 확인할 수 있었다.`,
  ],
  err: [
    (c) => `<b>산도의 오차.</b> 계산한 산도는 ${c.pct.toFixed(2)} %로 제품 표시값 6.0 %보다 높았다. 첫째 원인으로 NaOH 용액이 공기 중 이산화탄소를 흡수했을 가능성이 있다. 이번 실험에서는 NaOH를 당일 표정하지 않고 라벨 농도 0.1000 M을 그대로 계산에 썼는데, 실제 농도가 이보다 낮았다면 당량점까지 더 많은 부피가 들어가 산도가 실제보다 크게 계산된다. 둘째, 당량점 부근을 0.5 mL 간격으로 적가하여 당량점을 최대 0.25 mL 정도 지나쳐 판단했을 수 있다. 다음 실험에서는 프탈산수소칼륨(KHP)으로 NaOH를 먼저 표정하고, 당량점 부근에서는 0.1 mL씩 적가하면 오차를 줄일 수 있을 것이다.`,
    (c) => `<b>오차 원인.</b> 산도 ${c.pct.toFixed(2)} %는 표시값 6.0 %보다 약간 컸다. 가장 큰 원인은 NaOH 용액의 농도로 보인다. NaOH는 공기 중 이산화탄소를 흡수해 탄산나트륨이 되기 쉬운데, 표정 없이 0.1000 M으로 계산하였으므로 결과가 높게 나왔을 수 있다. 또한 뷰렛 눈금을 읽을 때 시차가 생겼을 수 있고, 당량점 근처의 적가 간격(0.5 mL)이 커서 당량점을 정확히 잡기 어려웠다. KHP로 NaOH를 표정하고 적가 간격을 줄이는 것이 개선 방법이다.`,
    (c) => `<b>오차.</b> 산도 ${c.pct.toFixed(2)} %는 표시값과 조금 차이가 있었다. 뷰렛 눈금을 읽을 때 오차가 있었을 수 있고, NaOH가 공기 중 이산화탄소를 흡수했을 수도 있다. 또 실험 중 용액을 충분히 젓지 못했을 수 있다.`,
  ],
};

const CONCL = [
  (c) => `pH 적정 곡선으로 구한 당량점에서 식초의 아세트산 농도는 ${c.c.toFixed(3)} M, 산도는 ${c.pct.toFixed(2)} %였으며, 표시 산도 6.0 %에 대한 상대 오차는 ${c.err >= 0 ? "+" : ""}${c.err.toFixed(1)} %였다. 반당량점 pH로 구한 pK<sub>a</sub>는 문헌값과 잘 맞았다.`,
  (c) => `식초의 산도는 ${c.pct.toFixed(2)} %(아세트산 ${c.c.toFixed(3)} M)로 측정되었고, 표시값 6.0 %와의 상대 오차는 ${c.err >= 0 ? "+" : ""}${c.err.toFixed(1)} %였다. 적정 곡선에서 당량점과 반당량점을 찾는 방법을 익힐 수 있었다.`,
];

export const variants = [
  { dir: null, name: "김태현", sid: "2024123045", major: "화학공학과", team: "3조", mates: "이준서, 박지민", veq: 26.25, pKa: 4.69, seed: 11, purpose: 0, theory: 0, read: 0, d: [0, 0, 0], concl: 0 },
  { dir: "01", name: "윤서아", sid: "2024123018", major: "화학공학과", team: "1조", mates: "최유진, 김도현", veq: 26.1, pKa: 4.72, seed: 23, purpose: 1, theory: 1, read: 1, d: [1, 1, 1], concl: 1 },
  { dir: "02", name: "장현우", sid: "2024123077", major: "신소재공학과", team: "5조", mates: "정해린, 문성민", veq: 26.4, pKa: 4.66, seed: 37, purpose: 0, theory: 1, read: 0, d: [1, 0, 0], concl: 0 },
  { dir: "03", name: "송다인", sid: "2024123052", major: "화학공학과", team: "4조", mates: "한유나, 백승호", veq: 26.6, pKa: 4.74, seed: 41, purpose: 1, theory: 1, read: 2, d: [2, 1, 2], concl: 1, weak: true },
  { dir: "04", name: "임재원", sid: "2024123009", major: "생명공학과", team: "2조", mates: "조은비, 서민규", veq: 26.2, pKa: 4.7, seed: 53, purpose: 0, theory: 0, read: 1, d: [0, 1, 1], concl: 0 },
];

const CSS = `
ol.steps { margin: 0 0 6px; padding-left: 1.6em; }
ol.steps li { margin: 0 0 2px; padding-left: 0.2em; }
.split { display: flex; gap: 14px; align-items: flex-start; }
.split > .tbl { flex: 0 0 46%; }
.split > figure { flex: 1; margin-top: 18px; }
.split { margin-top: 6px; }
td.n { text-align: center; font-variant-numeric: tabular-nums; }
.calc sup { font-size: 0.7em; }
.eq { text-align: center; margin: 2px 0 6px; font-size: 13px; }
`;

const RUN = (v) => `<div class="runhead"><span>일반화학실험 Ⅱ · 결과 보고서</span><span>${v.team} ${v.sid} ${v.name}</span></div>`;

export function html(v) {
  const data = measure(v);
  const c = calc(v);
  const eqPh = phAt(v.veq, v.veq, v.pKa);
  const halfPh = phAt(v.veq / 2, v.veq, v.pKa);
  const half = Math.ceil(data.length / 2);
  const rows = [];
  for (let i = 0; i < half; i++) {
    const a = data[i], b = data[i + half];
    rows.push([{ t: fmtV(a[0]), cls: "n" }, { t: a[1].toFixed(2), cls: "n" }, { t: b ? fmtV(b[0]) : "", cls: "n" }, { t: b ? b[1].toFixed(2) : "", cls: "n" }]);
  }

  const p1 = `<section class="page">${RUN(v)}
  <h1 class="title" data-kind="text" data-label="1쪽 제목">실험 7. 식초 속 아세트산의 정량</h1>
  <div class="subtitle">― pH 적정 곡선을 이용한 약산-강염기 적정 ―</div>
  <div class="meta">${table({
    label: "1쪽 머리말 · 제출 정보",
    rows: [
      [{ t: "과목", cls: "k" }, "일반화학실험 Ⅱ (목 3~5교시)", { t: "실험일", cls: "k" }, "2026. 11. 19."],
      [{ t: "학과 / 학번", cls: "k" }, `${v.major} / ${v.sid}`, { t: "이름", cls: "k" }, `${v.name} (${v.team})`],
      [{ t: "공동실험자", cls: "k" }, v.mates, { t: "제출일", cls: "k" }, "2026. 11. 25."],
    ],
  })}</div>
  ${heading("h2", "1. 실험 목적", "1쪽 소제목 · 실험 목적")}
  ${para(PURPOSE[v.purpose], "1쪽 {ord} 문단 · 실험 목적")}
  ${heading("h2", "2. 이론", "1쪽 소제목 · 이론")}
  ${para(THEORY[v.theory], "1쪽 {ord} 문단 · 이론")}
  ${heading("h2", "3. 시약 및 기구", "1쪽 소제목 · 시약 및 기구")}
  ${para(`시판 양조식초(표시 산도 6.0 %), 0.1000 M NaOH 용액, 페놀프탈레인 지시약, pH 완충 용액(4.01, 7.00, 10.01), 증류수 / 50 mL 뷰렛, 10 mL·25 mL 홀 피펫, 100 mL 부피 플라스크, 250 mL 비커, pH 미터, 자석 교반기`, "1쪽 {ord} 문단 · 시약 및 기구", "noindent")}
  ${heading("h2", "4. 실험 방법", "1쪽 소제목 · 실험 방법")}
  <div data-kind="text" data-label="1쪽 실험 방법 목록">${METHOD}</div>
  <div class="folio">- 1 -</div></section>`;

  const p2 = `<section class="page">${RUN(v)}
  ${heading("h2", "5. 실험 결과", "2쪽 소제목 · 실험 결과")}
  <figure data-kind="figure" data-label="2쪽 그림 1 · 적정 곡선" data-text="그림 1. 0.1000 M NaOH 적가에 따른 pH 변화(적정 곡선). 당량점 ${v.veq.toFixed(2)} mL, pH ${eqPh.toFixed(1)} / 반당량점 ${(v.veq / 2).toFixed(2)} mL, pH ${halfPh.toFixed(2)}">
    ${titrationSvg(data, v)}
    <figcaption><b>그림 1.</b> 0.1000 M NaOH 적가에 따른 pH 변화(적정 곡선)</figcaption>
  </figure>
  <div class="split">
  ${table({
    label: "2쪽 표 1 · NaOH 부피에 따른 pH",
    cap: "표 1. NaOH 적가 부피에 따른 pH",
    head: ["NaOH 부피 (mL)", "pH", "NaOH 부피 (mL)", "pH"],
    rows,
  })}
  <figure data-kind="figure" data-label="2쪽 그림 2 · ΔpH/ΔV 그래프" data-text="그림 2. 당량점 부근의 1차 미분 곡선(ΔpH/ΔV)">
    ${derivSvg(data, v)}
    <figcaption><b>그림 2.</b> 당량점 부근의 1차 미분 곡선(ΔpH/ΔV)</figcaption>
  </figure>
  </div>
  ${para(READ[v.read](v, eqPh, halfPh), "2쪽 {ord} 문단 · 그래프 해석")}
  <div class="folio">- 2 -</div></section>`;

  const p3 = `<section class="page">${RUN(v)}
  ${heading("h3", "결과 정리 및 계산", "3쪽 소제목 · 결과 정리")}
  ${table({
    label: "3쪽 표 2 · 결과 요약",
    cap: "표 2. 결과 요약",
    head: ["항목", "값"],
    colgroup: `<colgroup><col style="width:42%"><col style="width:58%"></colgroup>`,
    rows: [
      ["당량점 부피", `${v.veq.toFixed(2)} mL (pH ${eqPh.toFixed(1)})`],
      ["반당량점 pH = pK<sub>a</sub>", `${halfPh.toFixed(2)} (문헌값 4.76)`],
      ["식초 속 아세트산 농도", `${c.c.toFixed(3)} M`],
      ["산도 (w/v %)", `${c.pct.toFixed(2)} % (표시값 6.0 %)`],
      ["오차 (%)", `${c.err >= 0 ? "+" : ""}${c.err.toFixed(1)} %`],
    ],
  })}
  <div class="calc" data-kind="text" data-label="3쪽 계산 과정">
    <div class="row"><span class="lhs">① NaOH 몰수</span><span>0.1000 mol/L × ${(v.veq / 1000).toFixed(5)} L = ${sci(c.mol)} mol</span></div>
    <div class="row"><span class="lhs">② 아세트산 몰수</span><span>1 : 1 반응이므로 ${sci(c.mol)} mol</span></div>
    <div class="row"><span class="lhs">③ 희석액 농도</span><span>${sci(c.mol)} mol ÷ 0.02500 L = ${c.cDil.toFixed(4)} M</span></div>
    <div class="row"><span class="lhs">④ 식초 원액 농도</span><span>${c.cDil.toFixed(4)} M × (100.0 mL ÷ 10.00 mL) = ${c.c.toFixed(3)} M</span></div>
    <div class="row"><span class="lhs">⑤ 산도 (w/v %)</span><span>${c.c.toFixed(3)} mol/L × 60.05 g/mol = ${(c.c * 60.05).toFixed(1)} g/L → ${c.pct.toFixed(2)} g/100 mL</span></div>
    <div class="row"><span class="lhs">⑥ 표시값과 비교</span><span>(${c.pct.toFixed(2)} − 6.00) ÷ 6.00 × 100 = ${c.err >= 0 ? "+" : ""}${c.err.toFixed(1)} %</span></div>
  </div>
  ${heading("h2", "6. 고찰", "3쪽 소제목 · 고찰")}
  ${para(DISC.eq[v.d[0]](v, eqPh), "3쪽 {ord} 문단 · 고찰(당량점)")}
  ${para(DISC.pka[Math.min(v.d[1], 1)](v, halfPh), "3쪽 {ord} 문단 · 고찰(pKa)")}
  ${para(DISC.err[v.d[2]](c), "3쪽 {ord} 문단 · 고찰(오차 원인)")}
  ${heading("h2", "7. 결론", "3쪽 소제목 · 결론")}
  ${para(CONCL[v.concl](c), "3쪽 {ord} 문단 · 결론")}
  <div class="refs" data-kind="text" data-label="3쪽 참고문헌">
    <div>Chang, R., &amp; Overby, J. (2022). <i>일반화학</i> (제14판, 일반화학교재연구회 역). 사이플러스.</div>
    <div>Harris, D. C., &amp; Lucy, C. A. (2020). <i>Quantitative Chemical Analysis</i> (10th ed.). W. H. Freeman.</div>
  </div>
  <div class="folio">- 3 -</div></section>`;

  return doc({ title: `결과 보고서 ${v.name}`, css: CSS, body: p1 + p2 + p3 });
}
