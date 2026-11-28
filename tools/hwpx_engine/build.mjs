/**
 * Build a new HWPX document from simple blocks with the pinned engine.
 * Usage: node build.mjs <blocks.json> <out.hwpx>
 * blocks: [{type: "title"|"heading"|"paragraph"|"bullet"|"meta", text, align?: "center"|"right"},
 *          {type: "table", rows: [[...], ...], widths?: [relative weights], row_height_mm?: number,
 *           roles?: [[header|label|blank|total|text]], merges?: [[r1, c1, r2, c2]], row_heights_mm?: [mm per row]},
 *          {type: "approval", roles: ["담당", "팀장", ...]}  (a right-aligned 결재란)
 *          {type: "image", file, px_width, px_height, extension, width_mm, align?}  (a picture on its own line;
 *           with float: {x_mm, y_mm} it is placed there on the page, and with header: true as well it goes to the
 *           page header, on every page — engine/__init__.py moves it there after the export)
 *          {type: "page_break"}  (the next block starts on a new page)
 *          {type: "style", title|heading|body: {face, size, bold}, header_fill, margins_mm, trim_end?}]  (optional, first;
 *           trim_end: drop the empty paragraphs left after the last block)
 *          {type: "rule"}  (a horizontal line across the text column)
 * Any block may give keep_next: true (kept on one page with the block after it: a heading with its text, a picture
 * with its caption).
 * Text blocks may also carry size (pt) and bold, which win over their type's look, ratio (장평 %, this paragraph only)
 * and margin_mm / indent_mm (the paragraph's left indent, and the first line's offset from it: negative = hanging).
 * A table may give line_ratios: {"row,col": [장평 % per line of that cell's text, 0 = the table's]}. The style block may also give
 * ratio (장평 %, all text), line_spacing (%), header_mm / footer_mm.
 */
import {readFileSync} from 'node:fs';
import {readFile, writeFile} from 'node:fs/promises';
import {loadEngine} from './rhwp.mjs';

const engine = await loadEngine();
const blocks = JSON.parse(await readFile(process.argv[2], 'utf8'));
const clean = text => String(text ?? '').replace(/[\x00-\x1f\x7f]+/g, ' ').trim();
// Every paragraph gets an explicit format: a split paragraph otherwise inherits the previous one's (e.g. a bold title).
const STYLE = {
  title: {bold: true, fontSize: 1800}, heading: {bold: true, fontSize: 1300}, meta: {bold: false, fontSize: 900},
  paragraph: {bold: false, fontSize: 1000}, bullet: {bold: false, fontSize: 1000},
};
const CELL = {bold: false, fontSize: 1000}, HEADER_CELL = {bold: true, fontSize: 1000};
const MM = 283.465;
const anyAlign = blocks.some(block => block.align === 'center' || block.align === 'right');
const anyIndent = blocks.some(block => Number(block.margin_mm) > 0 || Number(block.indent_mm));
const anyRule = blocks.some(block => block.type === 'rule');
const NO_BORDER = {type: 0, width: 0, color: '#000000'};
// A department style (services/style_profile.py): fonts and sizes per role, the table heading colour, page margins.
const styleBlock = blocks.find(block => block.type === 'style');
let headerFill = '#e8ecf4';
if (styleBlock) {
  const face = spec => (spec && spec.face ? {fontFamily: String(spec.face).slice(0, 40)} : {});
  const size = spec => (spec && Number(spec.size) >= 600 && Number(spec.size) <= 4000 ? {fontSize: Math.round(Number(spec.size))} : {});
  const bold = spec => (spec && typeof spec.bold === 'boolean' ? {bold: spec.bold} : {});
  Object.assign(STYLE.title, face(styleBlock.title), size(styleBlock.title), bold(styleBlock.title));
  Object.assign(STYLE.heading, face(styleBlock.heading), size(styleBlock.heading), bold(styleBlock.heading));
  for (const role of ['paragraph', 'bullet', 'meta']) Object.assign(STYLE[role], face(styleBlock.body));
  const ratio = Number(styleBlock.body?.ratio);
  if (ratio >= 50 && ratio < 100) {
    for (const spec of [...Object.values(STYLE), CELL, HEADER_CELL]) spec.ratios = Array(7).fill(Math.round(ratio));
  }
  Object.assign(STYLE.paragraph, size(styleBlock.body)); Object.assign(STYLE.bullet, size(styleBlock.body));
  Object.assign(CELL, face(styleBlock.body)); Object.assign(HEADER_CELL, face(styleBlock.body));
  if (/^#[0-9a-f]{6}$/i.test(styleBlock.header_fill ?? '')) headerFill = styleBlock.header_fill;
}

const doc = engine.HwpDocument.createEmpty();
doc.createBlankDocument();
// a font face is set through the document's font id (fontFamily alone does not change the face)
for (const spec of [...Object.values(STYLE), CELL, HEADER_CELL]) {
  if (!spec.fontFamily) continue;
  try { spec.fontId = doc.findOrCreateFontId(spec.fontFamily); } catch { /* keep the default face */ }
  delete spec.fontFamily;
}
if (styleBlock?.margins_mm) {
  try {
    const page = JSON.parse(doc.getPageDef(0)), m = styleBlock.margins_mm, next = {...page};
    for (const [key, field] of [['left', 'marginLeft'], ['right', 'marginRight'], ['top', 'marginTop'], ['bottom', 'marginBottom']]) {
      if (Number(m[key]) >= 5 && Number(m[key]) <= 50) next[field] = Math.round(Number(m[key]) * MM);
    }
    for (const [key, field] of [['header_mm', 'marginHeader'], ['footer_mm', 'marginFooter']]) {
      const value = Number(styleBlock[key]);
      if (styleBlock[key] !== undefined && value >= 0 && value <= 30) next[field] = Math.round(value * MM);
    }
    doc.setPageDef(0, JSON.stringify(next));
  } catch { /* keep the default page */ }
}
const pageDef = () => JSON.parse(doc.getPageDef(0));
const lineSpacing = Number(styleBlock?.line_spacing) >= 80 && Number(styleBlock?.line_spacing) <= 300 ? Math.round(Number(styleBlock.line_spacing)) : 0;

/** Paragraph shape from a block: alignment, indents (the engine counts paragraph margins in half HWPUNITs), spacing. */
function paraLook(block) {
  const look = {};
  if (block.align === 'center' || block.align === 'right') look.alignment = block.align;
  else if (anyAlign) look.alignment = 'justify';
  if (Number.isFinite(Number(block.margin_mm)) && Number(block.margin_mm) > 0) look.marginLeft = Math.round(Number(block.margin_mm) * MM * 2);
  if (Number.isFinite(Number(block.indent_mm)) && Number(block.indent_mm) !== 0) look.indent = Math.round(Number(block.indent_mm) * MM * 2);
  if (lineSpacing) look.lineSpacing = lineSpacing;
  if (block.keep_next) look.keepWithNext = true;
  return look;
}
let p = 0;
const newParagraph = () => {
  doc.splitParagraph(0, p, doc.getParagraphLength(0, p));
  p += 1;
  // a paragraph split from a rule would carry the rule's border on
  if (anyRule) {
    try { doc.applyParaFormat(0, p, JSON.stringify({borderTop: NO_BORDER, borderBottom: NO_BORDER, borderLeft: NO_BORDER, borderRight: NO_BORDER})); } catch { /* keep */ }
  }
};

/**
 * Column widths from relative weights (sharing out the page's text width) and a minimum height for body rows, the
 * same way the editor sizes a table it types (web/src/editor/tableSize.ts). New tables have no merged cells.
 */
function sizeTable(tp, tc, rowCount, cols, widths, rowHeightMm, rowHeights, widthMm) {
  try {
    const updates = [];
    const page = pageDef();
    const textWidth = Math.max(10000, page.width - page.marginLeft - page.marginRight);
    const total = widthMm ? Math.min(textWidth, Math.round(widthMm * MM)) : textWidth;
    const weights = Array.isArray(widths) && widths.length === cols ? widths.map(w => (Number(w) > 0 ? Number(w) : 1)) : null;
    const sum = weights ? weights.reduce((a, b) => a + b, 0) : 0;
    const height = Number(rowHeightMm) >= 8 ? Math.min(120, Number(rowHeightMm)) * 283.465 : 0;
    for (let r = 0; r < rowCount; r++) {
      for (let c = 0; c < cols; c++) {
        const cell = r * cols + c;
        const props = JSON.parse(doc.getCellProperties(0, tp, tc, cell));
        const update = {cellIdx: cell};
        if (weights) update.widthDelta = Math.max(800, Math.round(total * weights[c] / sum)) - props.width;
        const own = Array.isArray(rowHeights) && Number(rowHeights[r]) >= 6 ? Math.min(120, Number(rowHeights[r])) * MM : 0;
        if (own) update.heightDelta = Math.round(own) - props.height;
        else if (height && r > 0) update.heightDelta = Math.round(height) - props.height;
        if (update.widthDelta || update.heightDelta) updates.push(update);
      }
    }
    if (updates.length) doc.resizeTableCells(0, tp, tc, JSON.stringify(updates));
  } catch { /* keep the engine's even layout */ }
}

/**
 * A new table keeps the overall height it was created with (rows × the default height) as it is resized, and the
 * engine stretches the rows to fill that height — rows set lower than the default (a PDF's 6.6 mm schedule rows) came
 * out about a quarter taller. Changing a cell's height through its properties makes the engine re-add the rows, so the
 * first cell is nudged and put back.
 */
function settleTableHeight(tp, tc) {
  try {
    const height = JSON.parse(doc.getCellProperties(0, tp, tc, 0)).height;
    doc.setCellProperties(0, tp, tc, 0, JSON.stringify({height: height + 1}));
    doc.setCellProperties(0, tp, tc, 0, JSON.stringify({height}));
  } catch { /* keep */ }
}

/** Form tables: shaded, bold, centred heading and label cells; bold totals; then the merged regions. */
function dressTable(tp, tc, rows, cols, roles, merges, fill = headerFill, aligns = null) {
  if (Array.isArray(roles)) {
    for (let r = 0; r < rows.length; r++) {
      for (let c = 0; c < cols; c++) {
        const role = roles[r]?.[c] ?? 'blank', cell = r * cols + c;
        if (role !== 'header' && role !== 'label' && role !== 'total') continue;
        try {
          doc.setCellProperties(0, tp, tc, cell, JSON.stringify({fillType: 'solid', fillColor: role === 'total' ? '#f3f4f7' : fill, verticalAlign: 1}));
          doc.applyParaFormatInCell(0, tp, tc, cell, 0, JSON.stringify({alignment: 'center'}));
        } catch { /* keep the plain cell */ }
      }
    }
  }
  // merge bottom-right regions first so earlier ones keep their coordinates
  for (const region of (Array.isArray(merges) ? merges : []).slice().sort((a, b) => b[0] - a[0] || b[1] - a[1])) {
    const [r1, c1, r2, c2] = region.map(Number);
    if ([r1, c1, r2, c2].some(n => !Number.isInteger(n) || n < 0) || r2 >= rows.length || c2 >= cols || (r1 === r2 && c1 === c2)) continue;
    try { doc.mergeTableCells(0, tp, tc, r1, c1, r2, c2); } catch { /* leave the cells apart */ }
  }
}

/** 결재란: a small table on the right with 결재 down the first column, the roles across, and a tall row to sign in. */
function approvalTable(roles) {
  const names = (Array.isArray(roles) ? roles : []).map(clean).filter(Boolean).slice(0, 6);
  if (!names.length) return;
  const cols = names.length + 1;
  const table = JSON.parse(doc.createTable(0, p, 0, 2, cols));
  sizeTable(table.paraIdx, table.controlIdx, 2, cols, [1, ...names.map(() => 2)], 0, [7, 16], 18 + names.length * 22);
  const put = (cell, text) => {
    doc.insertTextInCell(0, table.paraIdx, table.controlIdx, cell, 0, 0, text);
    doc.applyCharFormatInCell(0, table.paraIdx, table.controlIdx, cell, 0, 0, [...text].length, JSON.stringify(HEADER_CELL));
  };
  put(0, '결재');
  names.forEach((name, i) => put(1 + i, name));
  const roleGrid = [['label', ...names.map(() => 'header')], ['label', ...names.map(() => 'blank')]];
  dressTable(table.paraIdx, table.controlIdx, [0, 1], cols, roleGrid, [[0, 0, 1, 0]]);
  try {
    const props = JSON.parse(doc.getTableProperties(0, table.paraIdx, table.controlIdx));
    doc.setTableProperties(0, table.paraIdx, table.controlIdx, JSON.stringify({...props, horzAlign: 'Right', horzRelTo: 'Para'}));
  } catch { /* stays on the left */ }
  p = table.paraIdx;
}

/** A picture on its own line, as wide as asked (never wider than the text column), aligned like a paragraph. */
function picture(block, at) {
  let bytes;
  try { bytes = readFileSync(String(block.file)); } catch { return false; }
  const pxW = Math.max(1, Number(block.px_width) || 1), pxH = Math.max(1, Number(block.px_height) || 1);
  let column = 42_520;
  try { const page = pageDef(); column = page.width - page.marginLeft - page.marginRight; } catch { /* A4 default */ }
  let width = Number(block.width_mm) > 2 ? Number(block.width_mm) * MM : pxW * 75;
  width = Math.min(column, Math.max(MM * 3, width));
  const height = width * pxH / pxW;
  try {
    const placed = JSON.parse(doc.insertPicture(0, at, doc.getParagraphLength(0, at), '', bytes, Math.round(width), Math.round(height),
      pxW, pxH, String(block.extension || 'png'), `그림입니다. 원본 그림의 이름: ${String(block.name || 'image')}`));
    // a new body picture floats at the paper's corner; set in the line like a character it follows the text and the
    // paragraph's alignment
    const index = Number(placed?.controlIdx ?? -1);
    // a picture given a place on the page (logos side by side at the top) goes exactly there, keeping text clear
    const float = block.float && Number.isFinite(Number(block.float.x_mm)) && Number.isFinite(Number(block.float.y_mm)) ? block.float : null;
    if (index >= 0) {
      let props = {treatAsChar: true};
      if (float && block.header) {
        // in the page header: from the header's corner (the left margin, the top margin), in front of the header text
        const page = pageDef();
        props = {treatAsChar: false, vertRelTo: 'Para', horzRelTo: 'Para', vertAlign: 'Top', horzAlign: 'Left',
          vertOffset: Math.max(0, Math.round(Number(float.y_mm) * MM - page.marginTop)), horzOffset: Math.max(0, Math.round(Number(float.x_mm) * MM - page.marginLeft)),
          textWrap: 'InFrontOfText', allowOverlap: true};
      } else if (float) {
        props = {treatAsChar: false, vertRelTo: 'Paper', horzRelTo: 'Paper', vertAlign: 'Top', horzAlign: 'Left',
          vertOffset: Math.round(Number(float.y_mm) * MM), horzOffset: Math.round(Number(float.x_mm) * MM), textWrap: 'TopAndBottom'};
      }
      doc.setPictureProperties(0, Number(placed?.paraIdx ?? at), index, JSON.stringify(props));
    }
  } catch { return false; }
  if (block.align === 'center' || block.align === 'right' || anyAlign) {
    try { doc.applyParaFormat(0, at, JSON.stringify({alignment: block.align === 'center' || block.align === 'right' ? block.align : 'left'})); } catch { /* left */ }
  }
  // keep_next: the picture stays on the page of the line after it (its caption)
  if (block.keep_next) { try { doc.applyParaFormat(0, at, JSON.stringify({keepWithNext: true})); } catch { /* may part */ } }
  return true;
}

/** Text look for one block: its type's style, then its own size (pt) and weight when given. */
function lookOf(block) {
  const look = {...(STYLE[block.type] ?? STYLE.paragraph)};
  const size = Number(block.size);
  if (size >= 6 && size <= 72) look.fontSize = Math.round(size * 100);
  if (typeof block.bold === 'boolean') look.bold = block.bold;
  const ratio = Number(block.ratio);
  if (ratio >= 50 && ratio <= 200) look.ratios = Array(7).fill(Math.round(ratio));
  return JSON.stringify(look);
}

blocks.forEach((block, index) => {
  const last = index === blocks.length - 1;
  if (block.type === 'style') return;
  if (block.type === 'image' && block.header) return;  // after the body (see below)
  if (block.type === 'page_break') {
    // a forced page break (Ctrl+Enter) where the next block will start; never as the first or last thing
    if (index > 0 && !last) {
      try {
        const result = JSON.parse(doc.insertPageBreak(0, p, doc.getParagraphLength(0, p)));
        if (Number.isInteger(result?.paraIdx)) p = result.paraIdx;
      } catch { /* keep flowing */ }
    }
    return;
  }
  if (block.type === 'rule') {
    // an empty, very small line whose bottom border is the rule
    try {
      doc.insertText(0, p, 0, 'x');
      doc.applyCharFormat(0, p, 0, 1, JSON.stringify({fontSize: 300}));
      doc.deleteText(0, p, 0, 1);
      doc.applyParaFormat(0, p, JSON.stringify({borderBottom: {type: 1, width: 3, color: '#000000'}, borderTop: NO_BORDER,
        borderLeft: NO_BORDER, borderRight: NO_BORDER, lineSpacing: 100}));
    } catch { /* no rule */ }
    if (!last) newParagraph();
    return;
  }
  if (block.type === 'image') {
    // Every picture gets a paragraph of its own made with insertParagraph: the engine lost an in-line picture on save
    // when it sat in a paragraph made by splitting (with the page margins changed), or in the first paragraph (which
    // holds the page settings).
    try {
      if (p === 0) {
        doc.insertParagraph(0, 1);
        picture(block, 1);
        if (!last) { doc.insertParagraph(0, 2); p = 2; }
      } else {
        doc.insertParagraph(0, p);  // a fresh paragraph at p; the empty one the last block left moves down to p + 1
        picture(block, p);
        p += 1;
      }
    } catch { if (!last) newParagraph(); }
    return;
  }
  if (block.type === 'approval') { approvalTable(block.roles); if (!last) newParagraph(); return; }
  // A blank line before headings and after tables keeps sections readable.
  if (block.type === 'heading' && index > 0 && !['table', 'page_break', 'style'].includes(blocks[index - 1].type)) newParagraph();
  if (block.type === 'table') {
    const rows = (block.rows ?? []).filter(row => row.length);
    if (!rows.length) return;
    const cols = Math.max(...rows.map(row => row.length));
    // cells start with the paragraph shape of the line the table is put on; a line split from a hanging-indent
    // paragraph would hand every cell its left margin and indent (a time column then wraps "10:00-10:5 / 0") and
    // the body's line spacing (rows grow taller than printed), so that line is made plain first
    const cellSpacing = Number(block.line_spacing) >= 80 && Number(block.line_spacing) <= 300 ? Math.round(Number(block.line_spacing)) : 0;
    // cell_align "left": cells left-aligned even when the body is justified (공문서 서식, services/ai/official.py)
    try { doc.applyParaFormat(0, p, JSON.stringify({marginLeft: 0, indent: 0, marginRight: 0, ...(cellSpacing ? {lineSpacing: cellSpacing} : {}),
      ...(block.cell_align === 'left' ? {alignment: 'left'} : {})})); } catch { /* keep */ }
    const table = JSON.parse(doc.createTable(0, p, 0, rows.length, cols));
    sizeTable(table.paraIdx, table.controlIdx, rows.length, cols, block.widths, block.row_height_mm, block.row_heights_mm,
      Number(block.width_mm) > 10 ? Number(block.width_mm) : 0);
    const roles = Array.isArray(block.roles) ? block.roles : null;
    // a table may set its own text size (pt); a cell's text may hold line breaks (one paragraph per line)
    const size = Number(block.size) >= 6 && Number(block.size) <= 40 ? {fontSize: Math.round(Number(block.size) * 100)} : {};
    // a table read from a PDF may be set narrower than the body (its own 장평)
    if (Number(block.ratio) >= 50 && Number(block.ratio) <= 200) size.ratios = Array(7).fill(Math.round(Number(block.ratio)));
    rows.forEach((row, r) => row.forEach((value, c) => {
      const lines = String(value ?? '').split(/\r?\n/).map(clean);
      if (!lines.some(Boolean)) return;
      const cell = r * cols + c;
      const role = roles ? roles[r]?.[c] : (r === 0 && block.header !== false ? 'header' : 'text');
      const base = {...(role === 'header' || role === 'label' || role === 'total' ? HEADER_CELL : CELL), ...size};
      const look = JSON.stringify(base);
      // a line printed squeezed keeps its own narrower letters (else it wraps one line more than printed)
      const own = block.line_ratios?.[`${r},${c}`];
      lines.forEach((text, k) => {
        if (k > 0) {
          try { doc.splitParagraphInCell(0, table.paraIdx, table.controlIdx, cell, k - 1, [...lines[k - 1]].length); } catch { return; }
        }
        if (!text) return;
        const ratio = Array.isArray(own) ? Number(own[k]) : 0;
        doc.insertTextInCell(0, table.paraIdx, table.controlIdx, cell, k, 0, text);
        doc.applyCharFormatInCell(0, table.paraIdx, table.controlIdx, cell, k, 0, [...text].length,
          ratio >= 50 && ratio <= 200 ? JSON.stringify({...base, ratios: Array(7).fill(Math.round(ratio))}) : look);
      });
    }));
    // a table read from a PDF: cell padding as narrow as printed tables usually are (0.6 mm at the sides), so a time
    // or an amount that fit its column in the PDF fits here too
    const pad = Number(block.padding_mm);
    if (pad > 0 && pad < 5) {
      // the table's inner margin (cells don't set their own unless told to), 1.8 mm by default
      try {
        const props = JSON.parse(doc.getTableProperties(0, table.paraIdx, table.controlIdx));
        doc.setTableProperties(0, table.paraIdx, table.controlIdx, JSON.stringify({...props, paddingLeft: Math.round(pad * MM), paddingRight: Math.round(pad * MM)}));
      } catch { /* keep */ }
      // a new table's cells carry their own 1.8 mm margins, which the engine lays out with whatever the table says:
      // each cell is given the narrow one too (before merging, while cell r × cols + c is row r, column c). Left at
      // 1.8 mm, a 20 mm column held 3 mm less text than printed and its lines wrapped once more.
      for (let cell = 0; cell < rows.length * cols; cell++) {
        try {
          doc.setCellProperties(0, table.paraIdx, table.controlIdx, cell, JSON.stringify({
            applyInnerMargin: true, paddingLeft: Math.round(pad * MM), paddingRight: Math.round(pad * MM)}));
        } catch { /* keep this cell's margin */ }
      }
    }
    // cells centred or right-aligned as printed (a table read from a PDF says so per cell)
    if (Array.isArray(block.aligns)) {
      block.aligns.forEach((row, r) => (row || []).forEach((align, c) => {
        if (align !== 'center' && align !== 'right') return;
        try {
          doc.setCellProperties(0, table.paraIdx, table.controlIdx, r * cols + c, JSON.stringify({verticalAlign: 1}));
          const lines = String(rows[r]?.[c] ?? '').split(/\r?\n/).length;
          for (let k = 0; k < lines; k++) doc.applyParaFormatInCell(0, table.paraIdx, table.controlIdx, r * cols + c, k, JSON.stringify({alignment: align}));
        } catch { /* keep the cell as it is */ }
      }));
    }
    const tableFill = /^#[0-9a-f]{6}$/i.test(block.header_fill ?? '') ? block.header_fill : headerFill;
    if (roles || Array.isArray(block.merges)) dressTable(table.paraIdx, table.controlIdx, rows, cols, roles, block.merges, tableFill);
    if (Array.isArray(block.row_heights_mm) || Number(block.row_height_mm) >= 8) settleTableHeight(table.paraIdx, table.controlIdx);
    // a long table read from a PDF runs on to the next page as printed (cell by cell: a 재원 column merged down the
    // whole table leaves no row boundary to break at), instead of moving whole
    if (Array.isArray(block.row_heights_mm)) {
      // only this property: passing the table's whole set back re-applies its border fill to every cell (heading
      // shading lost)
      try { doc.setTableProperties(0, table.paraIdx, table.controlIdx, JSON.stringify({pageBreak: 1})); } catch { /* keep */ }
    }
    p = table.paraIdx;
    if (!last) newParagraph();
  } else {
    const text = clean(block.type === 'bullet' ? `• ${block.text}` : block.text);
    const style = lookOf(block);
    if (text) {
      doc.insertText(0, p, 0, text);
      doc.applyCharFormat(0, p, 0, [...text].length, style);
      // a split paragraph inherits the one before it (e.g. a centred title or a hanging indent), so once any block is
      // aligned or indented, every paragraph states its own shape
      const look = paraLook(block);
      if (anyAlign || anyIndent || lineSpacing) {
        try { doc.applyParaFormat(0, p, JSON.stringify({marginLeft: 0, indent: 0, ...look})); } catch { /* left */ }
      }
    } else {
      // An empty paragraph keeps the format it was split from (e.g. a bold heading); give it its own
      // through a placeholder character, so text written into it later looks right.
      doc.insertText(0, p, 0, 'x');
      doc.applyCharFormat(0, p, 0, 1, style);
      doc.deleteText(0, p, 0, 1);
    }
  }
  if (!last) newParagraph();
});

// 공문서 서식 (style block trim_end, services/ai/official.py): the empty paragraphs a table leaves behind collect at the
// end of the body; at 15 pt and 160 % line spacing they can start a blank last page, so they are removed
if (styleBlock?.trim_end) {
  try {
    // everything after the paragraph the last block was written in (p) is such a leftover
    for (let i = doc.getParagraphCount(0) - 1; i > p; i--) {
      if (doc.getParagraphLength(0, i) > 0) break;
      doc.deleteParagraph(0, i);
    }
  } catch { /* keep them */ }
}

// pictures repeated at the top of every page: a page header (made here) holds them. The engine cannot put a picture
// into a header itself, so each is placed in a paragraph of its own at the end and moved into the header after the
// export (engine/__init__.py)
const headerPictures = blocks.filter(block => block.type === 'image' && block.header && block.float);
if (headerPictures.length) {
  try {
    doc.createHeaderFooter(0, true, 0);
    for (const block of headerPictures) {
      const at = doc.getParagraphCount(0);
      doc.insertParagraph(0, at);
      picture(block, at);
    }
  } catch { /* no header */ }
}

await writeFile(process.argv[3], doc.exportHwpx());
doc.free();
