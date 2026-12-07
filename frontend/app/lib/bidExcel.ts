'use client';
/**
 * Excel files for the bid workflow:
 *  - remaining stock in the MSFT Bid_Template_Chip format (what is still for sale), with a
 *    per-order breakdown sheet;
 *  - a bid's pick list for the floor (which container, how many to take, how many stay).
 */
import type ExcelJS from 'exceljs';
// Static import: a dynamic import('file-saver') has no named saveAs in the production build.
import { saveAs } from 'file-saver';
import { CIRCULAR_CENTER, HARVEST_STATE } from '@/app/lib/chipSlots';
import type { Bid, Ledger, PickRow, StockPart } from '@/app/lib/bidApi';

const HDR_FILL: ExcelJS.Fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FF156082' } };
const HDR_FONT: Partial<ExcelJS.Font> = { bold: true, color: { argb: 'FFFFFFFF' } };
const styleHdr = (row: ExcelJS.Row) => row.eachCell(cell => { cell.fill = HDR_FILL; cell.font = HDR_FONT; });
const titleWords = (s: string) => s.toLowerCase().replace(/\b\w/g, ch => ch.toUpperCase());
const today = () => new Date().toISOString().slice(0, 10);

async function save(workbook: ExcelJS.Workbook, name: string) {
  const buf = await workbook.xlsx.writeBuffer();
  saveAs(new Blob([buf], { type: 'application/octet-stream' }), name);
}

export async function exportRemainingStock(parts: StockPart[]) {
  const ExcelJSMod = (await import('exceljs')).default;
  const workbook = new ExcelJSMod.Workbook();
  const left = parts.filter(p => p.available > 0).sort((a, b) => a.part.localeCompare(b.part));

  const ws = workbook.addWorksheet('Bid_Template_Chip');
  ws.columns = [{ width: 20 }, { width: 26 }, { width: 16 }, { width: 14 }, { width: 12 }, { width: 12 }, { width: 10 }, { width: 26 }];
  styleHdr(ws.addRow(['Item Number', 'Standard Description', 'Manufacturer', 'Circular Center', 'Item Group', 'Line Number', 'Quantity', 'Harvest State']));
  left.forEach((p, i) => ws.addRow([
    p.part, p.description, titleWords(p.manufacturer), CIRCULAR_CENTER, p.item_group, i + 1, p.available, HARVEST_STATE,
  ]));
  const total = ws.addRow(['', '', '', '', '', 'Total', '', '']);
  total.getCell(6).font = { bold: true };
  // Formula + cached result: Protected View does not recalculate, it shows the stored value.
  if (left.length) total.getCell(7).value = { formula: `SUM(G2:G${1 + left.length})`, result: left.reduce((t, p) => t + p.available, 0) };

  const bySo = workbook.addWorksheet('By SO');
  bySo.columns = [{ width: 20 }, { width: 16 }, { width: 12 }, { width: 12 }];
  styleHdr(bySo.addRow(['Item Number', 'SO No.', 'Harvested', 'Remaining']));
  for (const p of left) {
    for (const s of p.sos) if (s.available > 0) bySo.addRow([p.part, s.so_number, s.harvested, s.available]);
  }
  await save(workbook, `Remaining-Chips-${today()}.xlsx`);
}

const NUM = '#,##0';
const SOLD_FILL: ExcelJS.Fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FFFDF3D6' } };

// ───────────────────────── ledger sheets (bid summary + stock ledger)
/** One bid's column. `order`: that bid's part keys in its Bid lines order. */
type LedgerCol = { id: string; label: string; current?: boolean; order: string[] };
type LedgerRow = { key: string; part: string; manufacturer: string; item_group: string; harvested: number;
  removed: Record<string, number>; after: number;
  sos: { so_number: string; harvested: number; removed: Record<string, number>; after: number }[] };

const statusWord = (st: string | undefined) =>
  st === 'shipped' ? 'shipped' : st === 'reserved' ? 'reserved' : st ? 'released' : '';
const CURRENT_HDR_FILL: ExcelJS.Fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FFB8860B' } };
const EARLIER_CELL_FILL: ExcelJS.Fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FFDCEAF5' } };
const SECTION_FILL: ExcelJS.Fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FFF0EDE8' } };

/** Rows grouped by the NEWEST bid that took the part (newest bid's group first, each group in
 *  that bid's Bid lines order), then the parts no bid has taken, alphabetically. */
function groupRows(rows: LedgerRow[], cols: LedgerCol[]) {
  const groups = cols.map(() => [] as LedgerRow[]);
  const untouched: LedgerRow[] = [];
  for (const r of rows) {
    let idx = -1;
    for (let k = cols.length - 1; k >= 0; k--) if ((r.removed[cols[k].id] || 0) > 0) { idx = k; break; }
    (idx < 0 ? untouched : groups[idx]).push(r);
  }
  const out: { col: LedgerCol | null; rows: LedgerRow[] }[] = [];
  for (let k = cols.length - 1; k >= 0; k--) {
    if (!groups[k].length) continue;
    const pos = new Map(cols[k].order.map((key, i) => [key, i]));
    groups[k].sort((a, b) => (pos.get(a.key) ?? 1e9) - (pos.get(b.key) ?? 1e9) || a.part.localeCompare(b.part));
    out.push({ col: cols[k], rows: groups[k] });
  }
  if (untouched.length) out.push({ col: null, rows: untouched.sort((a, b) => a.part.localeCompare(b.part)) });
  return out;
}

/** Sheets: Summary (one row per part) and By SO — Part … Harvested | one column per bid (oldest
 *  first) | remainder; every row adds up (harvested − Σ bids = remainder) — grouped by bid, with a
 *  section row per group and every bid cell > 0 shaded; then one sheet per bid with just what it took. */
function ledgerSheets(workbook: ExcelJS.Workbook, title: string, meta: string, cols: LedgerCol[],
                      rows: LedgerRow[], lastLabel: string) {
  const sum = (xs: number[]) => xs.reduce((a, b) => a + b, 0);
  const groups = groupRows(rows, cols);
  const ordered = groups.flatMap(g => g.rows);
  const colLetter = (n: number) => {          // 1 → A … 27 → AA (many bids → many columns)
    let out = '';
    for (let x = n; x > 0; x = Math.floor((x - 1) / 26)) out = String.fromCharCode(65 + ((x - 1) % 26)) + out;
    return out;
  };
  const head = (ws: ExcelJS.Worksheet, t: string, cells: string[], currentAt: number[] = []) => {
    ws.addRow([t]).font = { bold: true, size: 13 };
    ws.addRow([meta]).font = { color: { argb: 'FF6B6760' } };
    ws.addRow([]);
    const h = ws.addRow(cells);
    styleHdr(h);
    h.alignment = { wrapText: true, vertical: 'middle' };
    h.height = 48;                                 // bid names wrap onto three lines
    currentAt.forEach(c => { h.getCell(c).fill = CURRENT_HDR_FILL; });
    return h;
  };
  const totals = (ws: ExcelJS.Worksheet, firstCol: number, first: number, last: number, values: number[]) => {
    const t = ws.addRow(['Total']);
    t.font = { bold: true };
    values.forEach((v, k) => {
      const c = firstCol + k;
      // Formula + cached result: Excel's Protected View shows the stored value, it does not recalculate.
      t.getCell(c).value = { formula: `SUM(${colLetter(c)}${first}:${colLetter(c)}${last})`, result: v };
      t.getCell(c).numFmt = NUM;
    });
  };
  const section = (ws: ExcelJS.Worksheet, col: LedgerCol | null, width: number) => {
    const label = col ? `${col.current ? 'This bid — ' : 'Sold in '}${col.label}` : 'Not sold in any bid';
    const r = ws.addRow([label]);
    r.font = { bold: true, color: { argb: col?.current ? 'FF7A4F0D' : 'FF3D3B37' } };
    for (let c = 1; c <= width; c++) r.getCell(c).fill = col?.current ? SOLD_FILL : SECTION_FILL;
    r.height = 20;
  };
  /** Number formats, bold current column, and the shading of every bid cell that took chips. */
  const paint = (row: ExcelJS.Row, lead: number, removed: Record<string, number>, currentRow: boolean) => {
    for (let c = lead + 1; c <= lead + cols.length + 2; c++) row.getCell(c).numFmt = NUM;
    cols.forEach((c, k) => {
      const cell = row.getCell(lead + 2 + k);
      if (c.current) cell.font = { bold: true };
      if (!currentRow && (removed[c.id] || 0) > 0) cell.fill = EARLIER_CELL_FILL;
    });
    if (currentRow) row.eachCell({ includeEmpty: true }, cell => { cell.fill = SOLD_FILL; });
  };
  const curCols = (lead: number) => cols.flatMap((c, k) => (c.current ? [lead + 2 + k] : []));
  const isCurrentRow = (removed: Record<string, number>) => cols.some(c => c.current && (removed[c.id] || 0) > 0);

  // ── Summary
  const ws = workbook.addWorksheet('Summary');
  const width = 3 + 1 + cols.length + 1;
  ws.columns = [{ width: 22 }, { width: 16 }, { width: 13 }, { width: 13 }, ...cols.map(() => ({ width: 20 })), { width: 15 }];
  head(ws, title, ['Part', 'Manufacturer', 'Item Group', 'Harvested', ...cols.map(c => `${c.label} removed`), lastLabel], curCols(3));
  ws.views = [{ state: 'frozen', ySplit: 4, xSplit: 3 }];
  const first = ws.rowCount + 1;
  for (const g of groups) {
    section(ws, g.col, width);
    for (const r of g.rows) {
      const row = ws.addRow([r.part, titleWords(r.manufacturer), r.item_group, r.harvested,
        ...cols.map(c => r.removed[c.id] || 0), r.after]);
      paint(row, 3, r.removed, isCurrentRow(r.removed));
    }
  }
  totals(ws, 4, first, ws.rowCount, [sum(ordered.map(r => r.harvested)),
    ...cols.map(c => sum(ordered.map(r => r.removed[c.id] || 0))), sum(ordered.map(r => r.after))]);

  // ── By SO
  const so = workbook.addWorksheet('By SO');
  const sWidth = 2 + 1 + cols.length + 1;
  so.columns = [{ width: 22 }, { width: 16 }, { width: 13 }, ...cols.map(() => ({ width: 20 })), { width: 15 }];
  head(so, `${title} — by SO`, ['Part', 'SO No.', 'Harvested', ...cols.map(c => `${c.label} removed`), lastLabel], curCols(2));
  so.views = [{ state: 'frozen', ySplit: 4, xSplit: 2 }];
  const sFirst = so.rowCount + 1;
  for (const g of groups) {
    section(so, g.col, sWidth);
    for (const r of g.rows) {
      const firstRow = so.rowCount + 1;
      r.sos.forEach((x, k) => {
        const row = so.addRow([k === 0 ? r.part : '', x.so_number, x.harvested, ...cols.map(c => x.removed[c.id] || 0), x.after]);
        paint(row, 2, x.removed, isCurrentRow(x.removed));
      });
      if (r.sos.length) frame(so, firstRow, so.rowCount, sWidth);   // one frame per part
    }
  }
  const all = ordered.flatMap(r => r.sos);
  totals(so, 3, sFirst, so.rowCount, [sum(all.map(x => x.harvested)),
    ...cols.map(c => sum(all.map(x => x.removed[c.id] || 0))), sum(all.map(x => x.after))]);

  // ── one sheet per bid: just what that bid took, in its Bid lines order
  const used = new Set(['Summary', 'By SO']);
  for (const c of cols) {
    const took = rows.filter(r => (r.removed[c.id] || 0) > 0);
    const pos = new Map(c.order.map((key, i) => [key, i]));
    took.sort((a, b) => (pos.get(a.key) ?? 1e9) - (pos.get(b.key) ?? 1e9) || a.part.localeCompare(b.part));
    let sheetName = c.label.replace(/\s*\((shipped|reserved|released)\)$/, '').replace(/[\[\]:*?/\\]/g, '-').slice(0, 31) || `Bid ${c.id}`;
    for (let n = 2; used.has(sheetName); n++) sheetName = `${sheetName.slice(0, 27)} (${n})`;
    used.add(sheetName);
    const b = workbook.addWorksheet(sheetName);
    b.columns = [{ width: 22 }, { width: 16 }, { width: 13 }, { width: 16 }];
    head(b, `${c.label}${c.current ? ' — this bid' : ''}`, ['Part', 'Manufacturer', 'Item Group', 'Removed'], c.current ? [4] : []);
    b.views = [{ state: 'frozen', ySplit: 4 }];
    const bFirst = b.rowCount + 1;
    for (const r of took) {
      const row = b.addRow([r.part, titleWords(r.manufacturer), r.item_group, r.removed[c.id]]);
      row.getCell(4).numFmt = NUM;
      row.getCell(4).font = { bold: true };
    }
    if (!took.length) b.addRow(['(nothing)']).font = { italic: true, color: { argb: 'FF6B6760' } };
    totals(b, 4, bFirst, Math.max(bFirst, b.rowCount), [sum(took.map(r => r.removed[c.id]))]);
  }
}

/** Stock summary of one bid, as a ledger up to and including this bid (frozen at confirm, so it
 *  never changes): Harvested | each earlier bid | this bid (highlighted) | After. */
export async function exportBidSummary(bid: Bid) {
  const snap = bid.snapshot;
  if (!snap) throw new Error('no snapshot');
  const name = bid.name || `Bid ${bid.id}`;
  const cur = String(bid.id);
  const curOrder: string[] = [];
  for (const l of bid.draft?.lines || []) if (l.part_key && !curOrder.includes(l.part_key)) curOrder.push(l.part_key);
  const cols: LedgerCol[] = [
    ...(snap.history || []).map(h => ({
      id: String(h.id), order: h.parts || [],
      label: `${h.name} (${statusWord(bid.history_status?.[String(h.id)] ?? h.status)})`,
    })),
    { id: cur, label: `${name} (${statusWord(bid.status)})`, current: true, order: curOrder },
  ];
  const harvested = (x: { before: number; harvested?: number; earlier?: Record<string, number> }) =>
    x.harvested ?? x.before + Object.values(x.earlier || {}).reduce((a, b) => a + b, 0);
  const rows: LedgerRow[] = snap.parts.map(p => ({
    key: p.key, part: p.part, manufacturer: p.manufacturer, item_group: p.item_group,
    harvested: harvested(p), removed: { ...(p.earlier || {}), [cur]: p.removed }, after: p.after,
    sos: p.sos.map(x => ({ so_number: x.so_number, harvested: harvested(x), removed: { ...(x.earlier || {}), [cur]: x.removed }, after: x.after })),
  }));
  const confirmed = new Date(snap.at);
  const meta = [
    bid.bid_date && `Bid date ${bid.bid_date}`,
    `Confirmed ${confirmed.toISOString().slice(0, 10)} ${confirmed.toTimeString().slice(0, 5)}`,
    bid.buyer && `Buyer ${bid.buyer}`, bid.po_number && `PO ${bid.po_number}`,
    bid.shipped_date && `Picked up ${bid.shipped_date}`,
    'Bids up to and including this one',
  ].filter(Boolean).join('   ·   ');
  const ExcelJSMod = (await import('exceljs')).default;
  const workbook = new ExcelJSMod.Workbook();
  ledgerSheets(workbook, `${name} — Stock summary`, meta, cols, rows, 'After');
  await save(workbook, `Bid-summary-${name.replace(/[^\w-]+/g, '_')}.xlsx`);
}

/** Live stock ledger over every reserved / shipped bid (inventory tab). */
export async function exportStockLedger(ledger: Ledger) {
  const cols: LedgerCol[] = ledger.bids.map(b => ({
    id: String(b.id), label: `${b.name} (${statusWord(b.status)})`, order: b.parts || [],
  }));
  const rows: LedgerRow[] = ledger.parts.map(p => ({
    key: p.key, part: p.part, manufacturer: p.manufacturer, item_group: p.item_group, harvested: p.harvested,
    removed: p.removed, after: p.available,
    sos: p.sos.map(x => ({ so_number: x.so_number, harvested: x.harvested, removed: x.removed, after: x.available })),
  }));
  const ExcelJSMod = (await import('exceljs')).default;
  const workbook = new ExcelJSMod.Workbook();
  ledgerSheets(workbook, 'Stock ledger', `As of ${today()}   ·   ${ledger.bids.length} bid(s), oldest first`, cols, rows, 'Available now');
  await save(workbook, `Stock-ledger-${today()}.xlsx`);
}

/** The floor's pick list. `draft`: printed before the bid is confirmed (prepare the chips while
 *  waiting for the PO) — nothing is taken from stock yet, and the sheet says so. */
// Pick-list highlights: what to take (green), a part sold out (red), a tray to split (orange),
// a part number to check (yellow row + the reason under the MPN).
const TAKE_FONT: Partial<ExcelJS.Font> = { bold: true, color: { argb: 'FF1F6B3A' } };
const SOLD_OUT_FONT: Partial<ExcelJS.Font> = { bold: true, color: { argb: 'FFC0392B' } };
const SPLIT_FONT: Partial<ExcelJS.Font> = { bold: true, color: { argb: 'FFD35400' } };
const NOTE_COLOR = 'FFB45309';
const SOLD_OUT_FMT = '#,##0;-#,##0;"Sold out"';

/** Why a line is yellow, in a few words: the buyer's spelling vs ours. */
function checkReason(buyer: string, ours: string, en = false) {
  const b = buyer.trim().toUpperCase(), o = ours.trim().toUpperCase();
  const extraBuyer = buyer.trim().slice(ours.trim().length), extraOurs = ours.trim().slice(buyer.trim().length);
  if (en) {
    if (b === o) return 'the screenshot was read two ways — check it against the screenshot';
    if (b.startsWith(o)) return `→ our part ${ours} (the buyer adds ${extraBuyer})`;
    if (o.startsWith(b)) return `→ our part ${ours} (ours adds ${extraOurs})`;
    return `→ our part ${ours} (spelled differently — check)`;
  }
  if (b === o) return '截图两段读法不一致，请对照截图';
  if (b.startsWith(o)) return `→ 我们的料号 ${ours}（Paul 多了 ${extraBuyer}）`;
  if (o.startsWith(b)) return `→ 我们的料号 ${ours}（我们多了 ${extraOurs}）`;
  return `→ 我们的料号 ${ours}（写法不同，请核对）`;
}

/** Pallet numbers spelled out ("#3, #5, #6") — never a range, "5–8" read as a minus sign or a
 *  quantity. The LP numbers are on the Containers sheet. */
const palletText = (ps: { seq: number; label: string }[]) => ps.map(p => `#${p.seq}`).join(', ');

/** A coloured frame around one part's rows (rows first..last, columns 1..cols). */
const FRAME: Partial<ExcelJS.Border> = { style: 'medium', color: { argb: 'FF156082' } };
function frame(ws: ExcelJS.Worksheet, first: number, last: number, cols: number) {
  for (let r = first; r <= last; r++) {
    for (let c = 1; c <= cols; c++) {
      const cell = ws.getCell(r, c);
      const b: Partial<ExcelJS.Borders> = { ...(cell.border || {}) };
      if (r === first) b.top = FRAME;
      if (r === last) b.bottom = FRAME;
      if (c === 1) b.left = FRAME;
      if (c === cols) b.right = FRAME;
      cell.border = b;
    }
  }
}

/** Container rows grouped by our part, parts in the order of the Bid lines sheet; within a part
 *  the incoming (SO → pallet) order is kept. */
export function byPart(rows: PickRow[], sheet: { part: string }[]) {
  const order = new Map<string, number>();
  sheet.forEach((l, i) => { if (!order.has(l.part)) order.set(l.part, i); });
  const groups = new Map<string, PickRow[]>();
  for (const r of rows) {
    if (!groups.has(r.part)) groups.set(r.part, []);
    groups.get(r.part)!.push(r);
  }
  return Array.from(groups.entries())
    .sort(([a], [b]) => (order.get(a) ?? 1e9) - (order.get(b) ?? 1e9))
    .map(([, g]) => g);
}

function printable(ws: ExcelJS.Worksheet, headerRow: number) {
  ws.pageSetup = {
    ...ws.pageSetup, orientation: 'landscape', paperSize: 9, fitToPage: true, fitToWidth: 1, fitToHeight: 0,
    printTitlesRow: `${headerRow}:${headerRow}`,
    margins: { left: 0.4, right: 0.4, top: 0.5, bottom: 0.5, header: 0.2, footer: 0.2 },
  };
  ws.views = [{ state: 'frozen', ySplit: headerRow }];
}

/** The floor's pick list, two sheets:
 *   1. Bid 清单 — the buyer's lines (as on the screenshot): which SO and pallets to take each from,
 *      and that SO's / the part's stock before → after;
 *   2. 拣货明细 — container by container, in floor order, with our part number (the labels).
 *  `draft`: printed before the bid is confirmed — nothing is taken from stock yet, and it says so.
 *  Confirmed bids use the stock frozen at confirm, so the numbers never change. */
export async function exportPickList(bid: Bid, rows: PickRow[], opts: { draft?: boolean } = {}) {
  const ExcelJSMod = (await import('exceljs')).default;
  const workbook = new ExcelJSMod.Workbook();
  const name = bid.name || `Bid ${bid.id}`;
  const en = !opts.draft;                          // the final pick list is English only
  const T = (draft: string, final: string) => (en ? final : draft);
  const meta = [
    bid.bid_date && `Bid date ${bid.bid_date}`, bid.buyer && `Buyer ${bid.buyer}`, bid.po_number && `PO ${bid.po_number}`,
    !opts.draft && bid.reserved_at && `Confirmed ${bid.reserved_at.slice(0, 10)}`,
  ].filter(Boolean).join('   ·   ');
  const head = (ws: ExcelJS.Worksheet, title: string, width: number) => {
    ws.addRow([`${opts.draft ? '草稿 DRAFT · ' : ''}${name} — ${title}`]).font = { bold: true, size: 13 };
    if (opts.draft) {
      const note = ws.addRow([`草稿：尚未扣库存（${today()} 导出）。收到 PO 并在系统按"确认扣库存"后才真正扣掉，扣之后的数量也要到那时才成立。`]);
      note.font = { bold: true, color: { argb: 'FFA8402B' } };
      for (let c = 1; c <= width; c++) note.getCell(c).fill = SOLD_FILL;
    }
    if (meta) ws.addRow([meta]).font = { color: { argb: 'FF6B6760' } };
    ws.addRow([]);
  };

  // ── 1. Bid lines: the buyer's lines → which SO
  const ws = workbook.addWorksheet(T('Bid 清单', 'Bid lines'));
  ws.columns = [{ width: 22 }, { width: 16 }, { width: 16 }, { width: 34 }, { width: 10 }, { width: 13 }, { width: 13 }, { width: 13 }, { width: 13 }];
  head(ws, T('拣货单 Pick list', 'Pick list'), 9);
  const hdr = ws.addRow(en
    ? ['MPN', 'Manufacturer', 'Take from SO', 'Pallets', 'Qty to take', 'SO stock before', 'SO stock after', 'Total stock before', 'Total stock after']
    : ['MPN', 'Manufacturer', '去哪张 SO 取', '托盘 Pallets', '本次取', '该 SO 扣之前', '该 SO 扣之后', '总库存 扣之前', '总库存 扣之后']);
  styleHdr(hdr);
  hdr.alignment = { wrapText: true, vertical: 'middle' };
  const headerRow = hdr.number;
  const num = (v: number | null) => (v == null ? '' : v);
  let grand = 0;
  for (const l of bid.sheet || []) {
    const groups = l.groups.length ? l.groups : [{ so_number: '—', take: 0, pallets: [], so_before: null, so_after: null }];
    const firstRow = ws.rowCount + 1;
    groups.forEach((g, k) => {
      const row = ws.addRow([
        k === 0 ? l.mpn_text : '', k === 0 ? titleWords(l.manufacturer || '') : '',
        g.so_number, palletText(g.pallets), g.take, num(g.so_before), num(g.so_after),
        k === 0 ? num(l.total_before) : '', k === 0 ? num(l.total_after) : '',
      ]);
      [5, 6, 7, 8, 9].forEach(c => { row.getCell(c).numFmt = NUM; });
      row.getCell(5).font = TAKE_FONT;
      // Two lines tall (more when the pallet list wraps), text centred vertically.
      const lines = Math.ceil(palletText(g.pallets).length / 32) || 1;
      row.height = Math.max(30, lines * 15 + 8);
      row.alignment = { vertical: 'middle' };
      row.getCell(4).alignment = { wrapText: true, vertical: 'middle' };
      if (k === 0 && l.total_after === 0) {            // the part is sold out after this bid
        row.getCell(9).numFmt = SOLD_OUT_FMT;
        row.getCell(9).font = SOLD_OUT_FONT;
      }
      if (l.yellow) row.eachCell({ includeEmpty: true }, c => { c.fill = SOLD_FILL; });
    });
    if (groups.length > 1) {
      const sub = ws.addRow(['', '', T('小计 Subtotal', 'Subtotal'), '', l.take, '', '', '', '']);
      sub.font = { bold: true, color: { argb: 'FF3D3B37' } };
      sub.getCell(5).numFmt = NUM;
      sub.eachCell({ includeEmpty: true }, c => { c.fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FFF0EDE8' } }; });
      sub.height = 22;
      sub.alignment = { vertical: 'middle' };
    }
    frame(ws, firstRow, ws.rowCount, 9);
    grand += l.take;
  }
  const tot = ws.addRow(['Total', '', '', '', grand, '', '', '', '']);
  tot.font = { bold: true };
  tot.getCell(5).numFmt = NUM;
  ws.addRow([]);
  const legend = ws.addRow(['']);
  legend.getCell(1).value = { richText: en ? [
    { text: 'Legend: ', font: { bold: true } },
    { text: 'Qty to take', font: TAKE_FONT }, { text: ' (green) = quantity to pick    ' },
    { text: 'Sold out', font: SOLD_OUT_FONT }, { text: ' = no stock of this part left    ' },
    { text: 'Yellow row', font: { bold: true, color: { argb: NOTE_COLOR } } },
    { text: ' = the buyer\'s part number differs slightly from ours — check it ("Our part" on page 2 is the number on the tray label)' },
  ] : [
    { text: '说明：', font: { bold: true } },
    { text: '本次取', font: TAKE_FONT }, { text: ' 绿色 = 要拿的数量　' },
    { text: 'Sold out', font: SOLD_OUT_FONT }, { text: ' = 这颗料全部卖完　' },
    { text: '黄色行', font: { bold: true, color: { argb: NOTE_COLOR } } },
    { text: ' = 截图料号和我们的料号不完全一样，请核对（第 2 页"我们的料号"就是盘上标签印的料号）' },
  ] };
  legend.font = { size: 10 };
  // Why each yellow line is yellow — listed under the legend, not inside the table.
  for (const l of (bid.sheet || []).filter(x => x.yellow)) {
    const r = ws.addRow(['']);
    r.getCell(1).value = { richText: [
      { text: `${en ? '   ' : '　'}• ${l.mpn_text} `, font: { bold: true, size: 10 } },
      { text: checkReason(l.mpn_text, l.part, en), font: { size: 10, color: { argb: NOTE_COLOR } } },
    ] };
  }
  printable(ws, headerRow);

  // ── 2. Containers: container by container
  const d = workbook.addWorksheet(T('拣货明细', 'Containers'));
  d.columns = [{ width: 18 }, { width: 20 }, { width: 18 }, { width: 36 }, { width: 22 }, { width: 11 }, { width: 9 }, { width: 11 }, { width: 6 }];
  head(d, T('拣货明细 Containers', 'Containers'), 9);
  // Per container: what was in it before this bid → taken → what stays in it (not the SO's total).
  const dh = d.addRow(en
    ? ['SO No.', 'Pallet', 'Our part', 'Container', 'Buyer MPN', 'In container', 'Take', 'Left in container', '✓']
    : ['SO No.', '托盘 Pallet', '我们的料号 Part', '盘条码 Container', 'Buyer MPN', '盘内原有', '取 Take', '盘内剩', '✓']);
  styleHdr(dh);
  // By "Our part", in the Bid lines order (then SO / pallet, as the rows arrive), one frame per part.
  for (const group of byPart(rows, bid.sheet || [])) {
    const firstRow = d.rowCount + 1;
    for (const r of group) {
      const row = d.addRow([r.so_number, `#${r.pallet_seq} ${r.pallet_label}`, r.part, r.barcode, r.mpn_text,
        r.left + r.take, r.take, r.left, '☐']);
      [6, 7, 8].forEach(c => { row.getCell(c).numFmt = NUM; });
      row.getCell(7).font = TAKE_FONT;
      if (r.left > 0) row.getCell(8).font = SPLIT_FONT;   // only part of the tray goes: count it out
    }
    frame(d, firstRow, d.rowCount, 9);
  }
  const dt = d.addRow(['', '', '', '', 'Total', '', rows.reduce((t, r) => t + r.take, 0), '', '']);
  dt.font = { bold: true };
  dt.getCell(7).numFmt = NUM;
  d.addRow([]);
  const dl = d.addRow(['']);
  dl.getCell(1).value = { richText: en ? [
    { text: 'Legend: ', font: { bold: true } },
    { text: 'Take', font: TAKE_FONT }, { text: ' (green) = quantity to pick from this container    ' },
    { text: 'Left in container', font: SPLIT_FONT }, { text: ' (orange) = only part of the tray goes: count it out, the rest stays in the tray' },
  ] : [
    { text: '说明：', font: { bold: true } },
    { text: '取', font: TAKE_FONT }, { text: ' 绿色 = 从这盘拿的数量　' },
    { text: '盘内剩', font: SPLIT_FONT }, { text: ' 橙色 = 这盘只拿一部分，数出来，剩下的留在原盘' },
  ] };
  dl.font = { size: 10 };
  printable(d, dh.number);

  await save(workbook, `${opts.draft ? 'DRAFT-' : ''}Pick-list-${name.replace(/[^\w-]+/g, '_')}.xlsx`);
}
