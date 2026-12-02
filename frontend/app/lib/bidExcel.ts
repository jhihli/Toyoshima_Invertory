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
  if (left.length) total.getCell(7).value = { formula: `SUM(G2:G${1 + left.length})` };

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
  head(ws, `${name} — 库存汇总 / Stock summary`, ['Part', 'Manufacturer', 'Item Group', '扣之前 Before', '本次扣掉 Removed', '扣之后 After']);
  const first = ws.rowCount + 1;
  for (const p of snap.parts) {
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
  ['D', 'E', 'F'].forEach((col, i) => {
    tot.getCell(4 + i).value = { formula: `SUM(${col}${first}:${col}${last})` };
    tot.getCell(4 + i).numFmt = NUM;
  });

  // ── By SO: the same, split per order
  const so = workbook.addWorksheet('By SO');
  so.columns = [{ width: 22 }, { width: 16 }, { width: 15 }, { width: 17 }, { width: 15 }];
  head(so, `${name} — by SO`, ['Part', 'SO No.', '扣之前 Before', '本次扣掉 Removed', '扣之后 After']);
  const sFirst = so.rowCount + 1;
  for (const p of snap.parts) {
    p.sos.forEach((s, i) => {
      const row = so.addRow([i === 0 ? p.part : '', s.so_number, s.before, s.removed, s.after]);
      [3, 4, 5].forEach(c => { row.getCell(c).numFmt = NUM; });
      if (s.removed) { row.eachCell(c => { c.fill = SOLD_FILL; }); row.getCell(4).font = { bold: true }; }
    });
  }
  const sLast = so.rowCount;
  const sTot = so.addRow(['Total', '', 0, 0, 0]);
  sTot.font = { bold: true };
  ['C', 'D', 'E'].forEach((col, i) => {
    sTot.getCell(3 + i).value = { formula: `SUM(${col}${sFirst}:${col}${sLast})` };
    sTot.getCell(3 + i).numFmt = NUM;
  });

  await save(workbook, `Bid-summary-${name.replace(/[^\w-]+/g, '_')}.xlsx`);
}

/** The floor's pick list. `draft`: printed before the bid is confirmed (prepare the chips while
 *  waiting for the PO) — nothing is taken from stock yet, and the sheet says so. */
/** "#1, 2, 13–24" — pallet numbers with runs collapsed. */
function palletRuns(seqs: number[]) {
  const out: string[] = [];
  for (let k = 0; k < seqs.length; k++) {
    let e = k;
    while (e + 1 < seqs.length && seqs[e + 1] === seqs[e] + 1) e++;
    out.push(e - k >= 2 ? `${seqs[k]}–${seqs[e]}` : seqs.slice(k, e + 1).join(', '));
    k = e;
  }
  return '#' + out.join(', ');
}

/** One or two pallets: with their LP numbers; more: numbers only (page 2 has the LPs). */
const palletText = (ps: { seq: number; label: string }[]) =>
  ps.length <= 2 ? ps.map(p => `#${p.seq} ${p.label}`).join(', ') : palletRuns(ps.map(p => p.seq));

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

  // ── 1. Bid 清单: the buyer's lines → which SO
  const ws = workbook.addWorksheet('Bid 清单');
  ws.columns = [{ width: 22 }, { width: 16 }, { width: 16 }, { width: 34 }, { width: 10 }, { width: 13 }, { width: 13 }, { width: 13 }, { width: 13 }];
  head(ws, '拣货单 Pick list', 9);
  const hdr = ws.addRow(['MPN', 'Manufacturer', '去哪张 SO 取', '托盘 Pallets', '本次取', '该 SO 扣之前', '该 SO 扣之后', '总库存 扣之前', '总库存 扣之后']);
  styleHdr(hdr);
  hdr.alignment = { wrapText: true, vertical: 'middle' };
  const headerRow = hdr.number;
  const num = (v: number | null) => (v == null ? '' : v);
  let grand = 0;
  for (const l of bid.sheet || []) {
    const groups = l.groups.length ? l.groups : [{ so_number: '—', take: 0, pallets: [], so_before: null, so_after: null }];
    groups.forEach((g, k) => {
      const row = ws.addRow([
        k === 0 ? l.mpn_text : '', k === 0 ? titleWords(l.manufacturer || '') : '',
        g.so_number, palletText(g.pallets), g.take, num(g.so_before), num(g.so_after),
        k === 0 ? num(l.total_before) : '', k === 0 ? num(l.total_after) : '',
      ]);
      [5, 6, 7, 8, 9].forEach(c => { row.getCell(c).numFmt = NUM; });
      row.getCell(5).font = { bold: true };
      row.getCell(4).alignment = { wrapText: true, vertical: 'top' };
      if (l.yellow) row.eachCell({ includeEmpty: true }, c => { c.fill = SOLD_FILL; });
    });
    if (groups.length > 1) {
      const sub = ws.addRow(['', '', '小计 Subtotal', '', l.take, '', '', '', '']);
      sub.font = { bold: true, color: { argb: 'FF3D3B37' } };
      sub.getCell(5).numFmt = NUM;
      sub.eachCell({ includeEmpty: true }, c => { c.fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FFF0EDE8' } }; });
    }
    grand += l.take;
  }
  const tot = ws.addRow(['Total', '', '', '', grand, '', '', '', '']);
  tot.font = { bold: true };
  tot.getCell(5).numFmt = NUM;
  if ((bid.sheet || []).some(l => l.yellow)) {
    ws.addRow([]);
    ws.addRow(['黄色：截图的料号和我们的料号不完全一样，请核对（第 2 页"我们的料号"就是盘上标签印的料号）。']).font = { italic: true, color: { argb: 'FF7A4F0D' } };
  }
  printable(ws, headerRow);

  // ── 2. 拣货明细: container by container
  const d = workbook.addWorksheet('拣货明细');
  d.columns = [{ width: 18 }, { width: 20 }, { width: 18 }, { width: 36 }, { width: 22 }, { width: 10 }, { width: 10 }, { width: 8 }];
  head(d, '拣货明细 Containers', 8);
  const dh = d.addRow(['SO No.', '托盘 Pallet', '我们的料号 Part', '盘条码 Container', 'Buyer MPN', '取 Take', '剩 Stays', '✓']);
  styleHdr(dh);
  for (const r of rows) {
    const row = d.addRow([r.so_number, `#${r.pallet_seq} ${r.pallet_label}`, r.part, r.barcode, r.mpn_text, r.take, r.left, '☐']);
    row.getCell(6).numFmt = NUM;
    row.getCell(7).numFmt = NUM;
  }
  const dt = d.addRow(['', '', '', '', 'Total', rows.reduce((t, r) => t + r.take, 0), '', '']);
  dt.font = { bold: true };
  dt.getCell(6).numFmt = NUM;
  printable(d, dh.number);

  await save(workbook, `${opts.draft ? 'DRAFT-' : ''}Pick-list-${name.replace(/[^\w-]+/g, '_')}.xlsx`);
}
