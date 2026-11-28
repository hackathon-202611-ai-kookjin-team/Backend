// 경영전략론 — 사례 분석 발표 자료(16:9, 6장). 수업용 가상 사례 「오늘의잔: 1,500원의 딜레마」.
// 팀마다 같은 케이스 자료를 쓰지만 디자인·문장·순서가 다르다.
export const id = "biz-case";
export const folder = "biz_case";
export const format = "slide";

const YEARS = ["2021", "2022", "2023", "2024", "2025"];
const STORES = [320, 510, 780, 1040, 1260];
const SALES = [4120, 3980, 3640, 3310, 3050]; // 점포당 월매출(만 원)

const THEMES = {
  cream: { bg: "#F6F1E8", ink: "#24190F", sub: "#6F6257", line: "#E2D7C5", accent: "#C2502E", second: "#2F5D62", card: "#FFFDF8", head: "Pretendard", titleW: 800 },
  navy: { bg: "#FFFFFF", ink: "#14213D", sub: "#5C6478", line: "#E1E5EE", accent: "#F2A900", second: "#14213D", card: "#F4F6FA", head: "Pretendard", titleW: 800 },
  green: { bg: "#F4F6F1", ink: "#1F2A1D", sub: "#5E6A5A", line: "#D9DFD2", accent: "#3E7B4F", second: "#A4573C", card: "#FFFFFF", head: "Gowun Batang", titleW: 700 },
  plain: { bg: "#FFFFFF", ink: "#222222", sub: "#666666", line: "#DDDDDD", accent: "#2E6BD1", second: "#E0812B", card: "#F7F7F7", head: "Pretendard", titleW: 700 },
};

function chartSvg(t, W = 700, H = 420) {
  const L = 58, R = 64, T = 30, B = 46;
  const n = YEARS.length;
  const bw = 62;
  const cx = (i) => L + ((i + 0.5) * (W - L - R)) / n;
  const yS = (v) => T + (1 - v / 1400) * (H - T - B);
  const yM = (v) => T + (1 - (v - 2500) / 2000) * (H - T - B);
  const g = [];
  for (let v = 0; v <= 1400; v += 350) g.push(`<line x1="${L}" x2="${W - R}" y1="${yS(v)}" y2="${yS(v)}" stroke="${t.line}"/><text x="${L - 10}" y="${yS(v) + 4}" text-anchor="end" class="tk">${v.toLocaleString()}</text>`);
  for (let v = 2500; v <= 4500; v += 500) g.push(`<text x="${W - R + 10}" y="${yM(v) + 4}" class="tk">${v.toLocaleString()}</text>`);
  const bars = STORES.map((v, i) => `<rect x="${cx(i) - bw / 2}" y="${yS(v)}" width="${bw}" height="${yS(0) - yS(v)}" rx="3" fill="${t.second}" opacity="${0.35 + i * 0.12}"/><text x="${cx(i)}" y="${yS(v) + 22}" text-anchor="middle" class="bv">${v.toLocaleString()}</text><text x="${cx(i)}" y="${H - B + 22}" text-anchor="middle" class="yr">${YEARS[i]}</text>`).join("");
  const pts = SALES.map((v, i) => `${cx(i)},${yM(v)}`).join(" ");
  const dots = SALES.map((v, i) => `<circle cx="${cx(i)}" cy="${yM(v)}" r="6" fill="${t.bg}" stroke="${t.accent}" stroke-width="3"/><text x="${cx(i)}" y="${yM(v) - 15}" text-anchor="middle" class="lv">${v.toLocaleString()}</text>`).join("");
  return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" xmlns="http://www.w3.org/2000/svg" font-family="Pretendard, sans-serif">
  <style>.tk{font-size:13px;fill:${t.sub}}.bv{font-size:14px;font-weight:700;fill:#fff}.yr{font-size:15px;font-weight:600;fill:${t.ink}}.lv{font-size:15px;font-weight:800;fill:${t.accent};paint-order:stroke;stroke:${t.bg};stroke-width:5px;stroke-linejoin:round}</style>
  ${g.join("")}
  <line x1="${L}" x2="${W - R}" y1="${yS(0)}" y2="${yS(0)}" stroke="${t.ink}" stroke-width="1.2"/>
  ${bars}
  <polyline points="${pts}" fill="none" stroke="${t.accent}" stroke-width="3.5" stroke-linejoin="round"/>
  ${dots}
  <text x="${L - 10}" y="${T - 12}" text-anchor="end" class="tk">(개)</text>
  <text x="${W - R + 10}" y="${T - 12}" class="tk">(만 원)</text>
</svg>`;
}

const FORCES = {
  rivalry: ["기존 경쟁자 간 경쟁", "매우 높음", "저가 브랜드 상위 5곳이 2년간 매장 2배, 같은 상권 반경 300 m 안에 평균 3.4곳"],
  entry: ["신규 진입 위협", "높음", "가맹비가 낮고 10평 소형 매장으로 창업 가능, 2025년에만 신규 저가 브랜드 7개"],
  subst: ["대체재 위협", "중간", "편의점 커피(1,000원대)·캡슐 커피. 다만 '출근길 매장 픽업' 수요는 대체가 어려움"],
  buyer: ["구매자의 교섭력", "높음", "브랜드를 바꾸는 데 드는 비용이 거의 없고, 배달·주문 앱으로 가격 비교가 쉬움"],
  supplier: ["공급자의 교섭력", "중간", "원두 국제 시세 2년간 +38%, 우유·컵 단가 상승. 본사 일괄 구매로 일부 흡수"],
};

const LEVEL_COLOR = (t, lv) => (lv.startsWith("매우") ? t.accent : lv === "높음" ? t.accent : t.sub);

export const variants = [
  {
    dir: null, theme: "cream", team: "3조", presenter: "정유나", members: ["정유나 (2022310457)", "김민혁 (2022310112)", "서지안 (2023310286)", "오세훈 (2022310539)"],
    coverTitle: "오늘의잔,<br>1,500원의 딜레마", coverSub: "저가 커피 브랜드의 가격 전략 재검토",
    s2title: "매장은 늘었는데, 점포당 매출은 줄었다",
    s2note: "본사 매출은 매장 수만큼 늘지만, 가맹점 한 곳이 가져가는 몫은 줄어드는 구조. 같은 상권 안에서 서로의 손님을 나눠 먹기 시작했다.",
    forces: ["rivalry", "entry", "subst", "buyer", "supplier"],
    s3title: "가격으로만 싸우기엔 판이 너무 붐빈다",
    s4title: "올리면 남지만, 손님이 남을지는 모른다",
    s5title: "제안: 1,500원은 지키고, 객단가는 ‘얹어서’ 올린다",
    cards: [0, 1, 2],
  },
  {
    dir: "01", theme: "navy", team: "1조", presenter: "한승우", members: ["한승우 (2022310078)", "이수아 (2023310402)", "박도겸 (2022310215)"],
    coverTitle: "1,500원을 지킬 것인가", coverSub: "오늘의잔 가격 전략 사례 분석",
    s2title: "성장의 그림자: 매장 수와 점포당 매출의 엇갈림",
    s2note: "출점 경쟁으로 상권이 겹치면서 매장 간 자기잠식이 나타남. 가맹점 수익성이 나빠지면 이탈·폐점으로 이어질 위험.",
    forces: ["rivalry", "buyer", "entry", "supplier", "subst"],
    s3title: "5 Forces 진단: 구매자와 경쟁자가 가격을 묶고 있다",
    s4title: "가격 시나리오 3안 비교",
    s5title: "제안: 가격은 그대로, 한 잔의 가치를 키운다",
    cards: [1, 0, 2],
  },
  {
    dir: "02", theme: "green", team: "2조", presenter: "노은채", members: ["노은채 (2023310044)", "황준호 (2022310367)", "최다현 (2023310191)", "문지성 (2022310420)"],
    coverTitle: "한 잔에 1,500원,<br>얼마나 더 버틸 수 있을까", coverSub: "경영전략론 사례 분석 · 오늘의잔",
    s2title: "많아진 매장, 얇아진 매출",
    s2note: "매장 수 증가가 브랜드 전체 성장으로 보이지만, 점포 단위로 보면 수익이 줄고 있음 → 가맹점주 입장에서는 위기.",
    forces: ["rivalry", "entry", "buyer", "subst", "supplier"],
    s3title: "산업 구조: 다섯 가지 힘 중 셋이 ‘높음’",
    s4title: "인상안 vs 유지안 vs 얹기안",
    s5title: "결론: 가격은 지키고 한 잔에 더 얹는다",
    cards: [0, 2, 1],
  },
  {
    dir: "03", theme: "plain", team: "5조", presenter: "배지훈", members: ["배지훈 (2023310333)", "윤하린 (2023310058)", "조성빈 (2022310271)"],
    coverTitle: "오늘의잔 가격 전략 분석", coverSub: "경영전략론 팀 과제",
    s2title: "매장 수와 점포당 매출 추이",
    s2note: "매장 수는 증가, 점포당 매출은 감소함.",
    forces: ["rivalry", "entry", "subst", "buyer", "supplier"],
    s3title: "5 Forces 분석",
    s4title: "가격 대안 비교",
    s5title: "제안",
    cards: [0, 1, 2],
    weak: true,
  },
];

const CARDS = [
  { head: "사이즈업 +500원", body: "L 사이즈 신설(원가 +80원). 1,500원 가격표는 그대로 두고, 원하는 손님만 더 낸다.", weak: "L 사이즈를 만들어 500원을 더 받는다." },
  { head: "아침 세트 2,900원", body: "아메리카노 + 베이글, 7~10시 한정. 출근길 손님의 객단가를 올리고 오전 시간대 매출을 키운다.", weak: "아침에 커피와 빵을 묶어 판다." },
  { head: "스탬프 보상 바꾸기", body: "10개 적립 시 ‘무료 1잔’ 대신 ‘사이즈업 쿠폰 2장’. 보상 원가를 줄이면서 사이즈업을 경험하게 한다.", weak: "스탬프 보상을 사이즈업 쿠폰으로 바꾼다." },
];

function css(t) {
  return `
@page { size: 1280px 720px; margin: 0; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.page { position: relative; width: 1280px; height: 720px; overflow: hidden; background: ${t.bg}; color: ${t.ink};
  font-family: Pretendard, sans-serif; page-break-after: always; break-after: page; padding: 52px 72px 40px; letter-spacing: -0.2px; }
.page:last-child { page-break-after: auto; }
.kicker { font-size: 15px; font-weight: 700; color: ${t.accent}; letter-spacing: 0.4px; margin-bottom: 8px; }
h1 { font-family: "${t.head}", Pretendard, sans-serif; font-weight: ${t.titleW}; font-size: 38px; line-height: 1.25; margin: 0; letter-spacing: -1px; }
.foot { position: absolute; left: 72px; right: 72px; bottom: 22px; display: flex; justify-content: space-between; font-size: 12.5px; color: ${t.sub}; }
.src { font-size: 12.5px; color: ${t.sub}; }
.row { display: flex; gap: 36px; }
.callout { background: ${t.card}; border-left: 5px solid ${t.accent}; padding: 16px 20px; border-radius: 4px; }
.callout .big { font-size: 40px; font-weight: 800; color: ${t.accent}; line-height: 1.1; }
.callout .lab { font-size: 15px; color: ${t.sub}; margin-top: 4px; }
.callout.second { border-left-color: ${t.second}; }
.callout.second .big { color: ${t.second}; }
.note { font-size: 18px; line-height: 1.65; }
table.ff { border-collapse: collapse; width: 100%; font-size: 19px; }
table.ff th { text-align: left; font-size: 14px; color: ${t.sub}; font-weight: 600; padding: 8px 12px; border-bottom: 2px solid ${t.ink}; }
table.ff td { padding: 17px 12px; border-bottom: 1px solid ${t.line}; vertical-align: top; line-height: 1.45; }
table.ff td.f { font-weight: 700; white-space: nowrap; }
table.ff td.lv { font-weight: 800; white-space: nowrap; }
table.cmp { border-collapse: collapse; width: 100%; font-size: 18px; }
table.cmp th { padding: 12px 14px; text-align: left; font-size: 17px; border-bottom: 2px solid ${t.ink}; }
table.cmp th.pick { color: ${t.accent}; }
table.cmp td { padding: 16px 14px; border-bottom: 1px solid ${t.line}; line-height: 1.45; vertical-align: top; }
table.cmp td.k { color: ${t.sub}; font-weight: 600; white-space: nowrap; }
table.cmp td.pick { background: ${t.card}; }
.cards { display: flex; gap: 24px; margin-top: 46px; }
.card { flex: 1; background: ${t.card}; border-radius: 10px; padding: 30px 28px 34px; min-height: 270px; border-top: 6px solid ${t.accent}; }
.card .tag { font-size: 14px; font-weight: 700; color: ${t.accent}; }
.card .hd { font-size: 31px; font-weight: 800; margin: 8px 0 12px; letter-spacing: -0.6px; }
.card .bd { font-size: 19px; line-height: 1.6; color: ${t.ink}; }
.kpi { margin-top: 40px; display: flex; gap: 0; border: 1.5px solid ${t.ink}; border-radius: 8px; overflow: hidden; }
.kpi > div { flex: 1; padding: 18px 22px; border-right: 1px solid ${t.line}; font-size: 15px; color: ${t.sub}; }
.kpi > div:last-child { border-right: 0; }
.kpi b { display: block; font-size: 27px; color: ${t.ink}; margin-top: 2px; }
.kpi .lbl { background: ${t.ink}; color: ${t.bg}; flex: 0 0 130px; font-weight: 800; font-size: 17px; display: flex; align-items: center; }
.steps { display: flex; gap: 0; margin-top: 50px; }
.step { flex: 1; padding: 0 22px 0 0; }
.step .n { font-size: 15px; font-weight: 800; color: ${t.accent}; border-top: 4px solid ${t.accent}; padding-top: 12px; }
.step .h { font-size: 27px; font-weight: 800; margin: 6px 0 8px; }
.step .b { font-size: 19px; line-height: 1.55; color: ${t.ink}; }
.risk { margin-top: 60px; display: grid; grid-template-columns: 1fr 1fr; gap: 16px 32px; }
.risk div { font-size: 19px; line-height: 1.5; padding-left: 16px; border-left: 3px solid ${t.line}; }
.risk b { color: ${t.accent}; }
`;
}

const FOOT = (v, p) => `<div class="foot"><span>경영전략론 · ${v.team} · 오늘의잔 사례 분석</span><span>${p} / 6</span></div>`;

export function html(v) {
  const t = THEMES[v.theme];
  const W = v.weak;

  const s1 = `<section class="page" style="padding:0">
    <div data-overflow-ok style="position:absolute;right:-36px;top:268px;font:900 300px/1 Pretendard;color:transparent;-webkit-text-stroke:2px ${t.accent};opacity:.32;letter-spacing:-14px">1,500</div>
    <div style="position:absolute;left:72px;top:118px;width:820px">
      <div class="kicker" data-kind="text" data-label="1번 슬라이드 · 과목과 팀">경영전략론 · 사례 분석 발표 · ${v.team}</div>
      <h1 style="font-size:66px;line-height:1.15;letter-spacing:-2px;margin-top:16px" data-kind="text" data-label="1번 슬라이드 · 표지 제목">${v.coverTitle}</h1>
      <div style="font-size:26px;color:${t.sub};margin-top:22px" data-kind="text" data-label="1번 슬라이드 · 부제">${v.coverSub}</div>
    </div>
    <div style="position:absolute;left:72px;bottom:62px;font-size:16px;line-height:1.7;color:${t.ink}" data-kind="text" data-label="1번 슬라이드 · 팀원">
      <div style="font-weight:700;color:${t.accent}">발표 ${v.presenter}</div>${v.members.join(" · ")}<div style="color:${t.sub}">2026. 11. 20. 　케이스: 「오늘의잔: 1,500원의 딜레마」(수업용 가상 사례)</div>
    </div>
  </section>`;

  const s2 = `<section class="page">
    <div class="kicker">01 　문제 정의</div>
    <h1 data-kind="text" data-label="2번 슬라이드 · 제목">${v.s2title}</h1>
    <div class="row" style="margin-top:22px;align-items:flex-start">
      <figure style="margin:0;flex:0 0 720px" data-kind="figure" data-label="2번 슬라이드 · 매장 수·점포당 매출 그래프" data-text="그래프: 오늘의잔 매장 수(막대, 개)와 점포당 월매출(선, 만 원), 2021~2025. 매장 수 320→510→780→1,040→1,260 / 점포당 월매출 4,120→3,980→3,640→3,310→3,050">
        <div style="display:flex;gap:22px;font-size:14px;color:${t.sub};margin:0 0 2px 58px"><span><i style="display:inline-block;width:14px;height:14px;background:${t.second};opacity:.7;vertical-align:-2px;margin-right:6px"></i>매장 수 (개)</span><span><i style="display:inline-block;width:18px;height:3px;background:${t.accent};vertical-align:4px;margin-right:6px"></i>점포당 월매출 (만 원)</span></div>
        ${chartSvg(t)}
      </figure>
      <div style="flex:1;display:flex;flex-direction:column;gap:16px;padding-top:30px">
        <div class="callout second" data-kind="text" data-label="2번 슬라이드 · 매장 수 증가"><div class="big">3.9배</div><div class="lab">매장 수 (2021 → 2025)</div></div>
        <div class="callout" data-kind="text" data-label="2번 슬라이드 · 점포당 매출 감소"><div class="big">−26%</div><div class="lab">점포당 월매출 (같은 기간)</div></div>
        <div class="note" style="font-size:16.5px" data-kind="text" data-label="2번 슬라이드 · 해석">${v.s2note}</div>
      </div>
    </div>
    <div class="src" style="position:absolute;left:72px;bottom:46px">자료: 케이스 부록 표 2 「연도별 매장 수와 점포당 월평균 매출」</div>
    ${FOOT(v, 2)}
  </section>`;

  const rows = v.forces
    .map((k) => {
      const [f, lv, why] = FORCES[k];
      return `<tr><td class="f">${f}</td><td class="lv" style="color:${LEVEL_COLOR(t, lv)}">${lv}</td><td>${W ? why.split(/[,.]/)[0] : why}</td></tr>`;
    })
    .join("");
  const s3 = `<section class="page">
    <div class="kicker">02 　산업 구조 진단</div>
    <h1 data-kind="text" data-label="3번 슬라이드 · 제목">${v.s3title}</h1>
    <div class="row" style="margin-top:26px">
      <div style="flex:0 0 790px" data-kind="table" data-label="3번 슬라이드 · 5 Forces 표">
        <table class="ff"><tr><th style="width:190px">5 Forces</th><th style="width:100px">강도</th><th>근거 (케이스 자료)</th></tr>${rows}</table>
      </div>
      <div style="flex:1;padding-top:8px">
        <div class="callout" data-kind="text" data-label="3번 슬라이드 · 구매자 설문"><div class="big">62%</div><div class="lab" style="font-size:16px;line-height:1.5;color:${t.ink}">“200원만 더 싸면<br>다른 브랜드로 옮긴다”</div><div class="lab" style="font-size:13px">케이스 설문, 저가 커피 이용자 412명</div></div>
        <div class="note" style="margin-top:24px;font-size:18px" data-kind="text" data-label="3번 슬라이드 · 시사점">${W ? "경쟁이 심하다." : "손님은 쉽게 옮기고, 경쟁자는 계속 들어온다. <b>가격을 올리는 쪽이 먼저 손님을 잃는 구조</b>라서 단독 인상은 위험하다."}</div>
      </div>
    </div>
    ${FOOT(v, 3)}
  </section>`;

  const s4 = `<section class="page">
    <div class="kicker">03 　선택지 비교</div>
    <h1 data-kind="text" data-label="4번 슬라이드 · 제목">${v.s4title}</h1>
    <div style="margin-top:26px" data-kind="table" data-label="4번 슬라이드 · 가격 시나리오 비교표">
    <table class="cmp">
      <tr><th style="width:190px"></th><th>A. 현 가격 유지<br><span style="font-weight:500;font-size:14px">아메리카노 1,500원</span></th><th>B. 가격 인상<br><span style="font-weight:500;font-size:14px">아메리카노 1,800원</span></th><th class="pick">C. 유지 + 얹기 ✔<br><span style="font-weight:500;font-size:14px">1,500원 + 사이즈업·세트</span></th></tr>
      <tr><td class="k">예상 판매량</td><td>100 (기준)</td><td>82 ~ 55<br><span class="src">평균 탄력성 −0.9 적용 시 / 설문 기준 이탈 시</span></td><td class="pick">100</td></tr>
      <tr><td class="k">잔당 공헌이익</td><td>310원</td><td>610원</td><td class="pick">310원 + 사이즈업 420원<br><span class="src">(손님 25%가 사이즈업한다고 가정)</span></td></tr>
      <tr><td class="k">점포 월 공헌이익</td><td>100</td><td>161 ~ 108</td><td class="pick"><b>134</b></td></tr>
      <tr><td class="k">위험</td><td>원두값 상승을 흡수하지 못함</td><td>경쟁사가 따라 올리지 않으면 손님 이탈, ‘1,500원’ 이미지 상실</td><td class="pick">사이즈업 구매율이 가정보다 낮으면 효과 감소</td></tr>
    </table></div>
    <div class="src" style="margin-top:12px" data-kind="text" data-label="4번 슬라이드 · 계산 주석">점포 월 공헌이익 = 판매량 × 잔당 공헌이익, A안을 100으로 둔 지수. 원가 자료: 케이스 부록 표 4.</div>
    ${FOOT(v, 4)}
  </section>`;

  const cards = v.cards
    .map((i, pos) => {
      const c = CARDS[i];
      const tag = `제안 ${pos + 1}`;
      return `<div class="card" data-kind="text" data-label="5번 슬라이드 · ${tag} ${c.head.split(" ")[0]}"><div class="tag">${tag}</div><div class="hd">${c.head}</div><div class="bd">${W ? c.weak : c.body}</div></div>`;
    })
    .join("");
  const s5 = `<section class="page">
    <div class="kicker">04 　전략 제안</div>
    <h1 data-kind="text" data-label="5번 슬라이드 · 제목">${v.s5title}</h1>
    <div class="cards">${cards}</div>
    <div class="kpi" data-kind="text" data-label="5번 슬라이드 · KPI">
      <div class="lbl">KPI · 6개월</div>
      <div>객단가<b>2,150 → 2,500원</b></div>
      <div>사이즈업 구매율<b>25% 이상</b></div>
      <div>월 재방문<b>4.2회 유지</b></div>
    </div>
    ${FOOT(v, 5)}
  </section>`;

  const s6 = `<section class="page">
    <div class="kicker">05 　실행과 위험 관리</div>
    <h1 data-kind="text" data-label="6번 슬라이드 · 제목">${W ? "실행 계획" : "전국에 펴기 전에, 직영점 3곳에서 8주 먼저"}</h1>
    <div class="steps" data-kind="text" data-label="6번 슬라이드 · 실행 단계">
      <div class="step"><div class="n">1~2주</div><div class="h">테스트 준비</div><div class="b">직영점 3곳(오피스·대학가·주거) 선정, L 사이즈 컵·메뉴판 교체</div></div>
      <div class="step"><div class="n">3~8주</div><div class="h">현장 테스트</div><div class="b">사이즈업 구매율·객단가·재방문을 주 단위로 측정, 비교 매장 3곳과 대조</div></div>
      <div class="step"><div class="n">9주~</div><div class="h">확대 여부 결정</div><div class="b">구매율 20% 미만이면 세트 중심으로 조정, 넘으면 가맹점 순차 도입</div></div>
    </div>
    <div class="risk" data-kind="text" data-label="6번 슬라이드 · 위험과 대응">
      <div><b>경쟁사 모방</b> — 사이즈업은 쉽게 따라 할 수 있음 → 세트·스탬프와 묶어 ‘오늘의잔식 아침’으로 기억되게</div>
      <div><b>가맹점 부담</b> — L 컵 재고·교육 비용 → 본사가 첫 3개월 컵 비용 50% 지원</div>
    </div>
    <div data-kind="text" data-label="6번 슬라이드 · 한 줄 결론" style="position:absolute;left:72px;right:72px;bottom:64px;background:${t.ink};color:${t.bg};border-radius:8px;padding:20px 28px;font-size:21px;font-weight:700;letter-spacing:-0.4px">${W ? "결론: 가격을 유지하면서 객단가를 올리는 방안을 추천한다." : "정리 — 1,500원은 가격이 아니라 브랜드의 약속이다. 더 벌어야 할 몫은 손님이 고르는 ‘얹는 메뉴’에서 만든다."}</div>
    ${FOOT(v, 6)}
  </section>`;

  return `<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>오늘의잔 ${v.team}</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/static/pretendard.min.css">
<link href="https://fonts.googleapis.com/css?family=Gowun+Batang:400,700&display=block" rel="stylesheet">
<style>${css(t)}</style></head><body>${s1}${s2}${s3}${s4}${s5}${s6}</body></html>`;
}
