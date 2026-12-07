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
import type { Bid, PickRow, StockPart } from '@/app/lib/bidApi';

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

/** Stock summary of one bid: every part before / removed / after, as frozen at confirm. */
export async function exportBidSummary(bid: Bid) {
  const snap = bid.snapshot;
  if (!snap) throw new Error('no snapshot');
  // Parts sold in this bid first, in the Bid lines order; then the untouched ones, alphabetically.
  const lineOrder = new Map<string, number>();
  (bid.draft?.lines || []).forEach((l, i) => { if (l.part_key && !lineOrder.has(l.part_key)) lineOrder.set(l.part_key, i); });
  const parts = [...snap.parts].sort((a, b) => {
    const sa = a.removed > 0 ? 0 : 1, sb = b.removed > 0 ? 0 : 1;
    if (sa !== sb) return sa - sb;
    if (sa === 0) return (lineOrder.get(a.key) ?? 1e9) - (lineOrder.get(b.key) ?? 1e9);
    return a.part.localeCompare(b.part);
  });
  const ExcelJSMod = (await import('exceljs')).default;
  const workbook = new ExcelJSMod.Workbook();
  const confirmed = new Date(snap.at);
  const stamp = `${confirmed.toISOString().slice(0, 10)} ${confirmed.toTimeString().slice(0, 5)}`;
  const meta = [
    bid.bid_date && `Bid date ${bid.bid_date}`, `Confirmed ${stamp}`,
    bid.buyer && `Buyer ${bid.buyer}`, bid.po_number && `PO ${bid.po_number}`,
    bid.shipped_date && `Picked up ${bid.shipped_date}`,
  ].filter(Boolean).join('   ·   ');

  const head = (ws: ExcelJS.Worksheet, title: string, cols: string[]) => {
    ws.addRow([title]).font = { bold: true, size: 13 };
    ws.addRow([meta]).font = { color: { argb: 'FF6B6760' } };
    ws.addRow([]);
    styleHdr(ws.addRow(cols));
    ws.views = [{ state: 'frozen', ySplit: 4 }];
  };
  const name = bid.name || `Bid ${bid.id}`;

  // ── Summary: one row per part (every part, sold or not)
  const ws = workbook.addWorksheet('Summary');
  ws.columns = [{ width: 22 }, { width: 16 }, { width: 13 }, { width: 15 }, { width: 17 }, { width: 15 }];
  head(ws, `${name} — Stock summary`, ['Part', 'Manufacturer', 'Item Group', 'Before', 'Removed', 'After']);
  const first = ws.rowCount + 1;
  for (const p of parts) {
    const row = ws.addRow([p.part, titleWords(p.manufacturer), p.item_group, p.before, p.removed, p.after]);
    [4, 5, 6].forEach(c => { row.getCell(c).numFmt = NUM; });
    if (p.removed) {
      row.eachCell(c => { c.fill = SOLD_FILL; });
      row.getCell(5).font = { bold: true };
    }
  }
  const last = ws.rowCount;
  const tot = ws.addRow(['Total', '', '', 0, 0, 0]);
  tot.font = { bold: true };
  const sums = [snap.before, snap.removed, snap.after];
  ['D', 'E', 'F'].forEach((col, i) => {
    // Formula + cached result: Excel's Protected View shows the stored value, it does not recalculate.
    tot.getCell(4 + i).value = { formula: `SUM(${col}${first}:${col}${last})`, result: sums[i] };
    tot.getCell(4 + i).numFmt = NUM;
  });

  // ── By SO: the same, split per order
  const so = workbook.addWorksheet('By SO');
  so.columns = [{ width: 22 }, { width: 16 }, { width: 15 }, { width: 17 }, { width: 15 }];
  head(so, `${name} — by SO`, ['Part', 'SO No.', 'Before', 'Removed', 'After']);
  const sFirst = so.rowCount + 1;
  for (const p of parts) {
    p.sos.forEach((s, i) => {
      const row = so.addRow([i === 0 ? p.part : '', s.so_number, s.before, s.removed, s.after]);
      [3, 4, 5].forEach(c => { row.getCell(c).numFmt = NUM; });
      if (s.removed) { row.eachCell(c => { c.fill = SOLD_FILL; }); row.getCell(4).font = { bold: true }; }
    });
  }
  const sLast = so.rowCount;
  const sTot = so.addRow(['Total', '', 0, 0, 0]);
  sTot.font = { bold: true };
  const soSums = [0, 0, 0];
  for (const p of snap.parts) for (const x of p.sos) { soSums[0] += x.before; soSums[1] += x.removed; soSums[2] += x.after; }
  ['C', 'D', 'E'].forEach((col, i) => {
    sTot.getCell(3 + i).value = { formula: `SUM(${col}${sFirst}:${col}${sLast})`, result: soSums[i] };
    sTot.getCell(3 + i).numFmt = NUM;
  });

  await save(workbook, `Bid-summary-${name.replace(/[^\w-]+/g, '_')}.xlsx`);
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
