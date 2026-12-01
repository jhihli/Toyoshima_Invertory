'use client';
/**
 * Excel files for the bid workflow:
 *  - remaining stock in the MSFT Bid_Template_Chip format (what is still for sale), with a
 *    per-order breakdown sheet;
 *  - a bid's pick list for the floor (which container, how many to take, how many stay).
 */
import type ExcelJS from 'exceljs';
import { CIRCULAR_CENTER, HARVEST_STATE } from '@/app/lib/chipSlots';
import type { Bid, PickRow, StockPart } from '@/app/lib/bidApi';

const HDR_FILL: ExcelJS.Fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FF156082' } };
const HDR_FONT: Partial<ExcelJS.Font> = { bold: true, color: { argb: 'FFFFFFFF' } };
const styleHdr = (row: ExcelJS.Row) => row.eachCell(cell => { cell.fill = HDR_FILL; cell.font = HDR_FONT; });
const titleWords = (s: string) => s.toLowerCase().replace(/\b\w/g, ch => ch.toUpperCase());
const today = () => new Date().toISOString().slice(0, 10);

async function save(workbook: ExcelJS.Workbook, name: string) {
  const { saveAs } = await import('file-saver');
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

export async function exportPickList(bid: Bid, rows: PickRow[]) {
  const ExcelJSMod = (await import('exceljs')).default;
  const workbook = new ExcelJSMod.Workbook();
  const ws = workbook.addWorksheet('Pick list');
  ws.columns = [{ width: 12 }, { width: 18 }, { width: 18 }, { width: 34 }, { width: 18 }, { width: 10 }, { width: 10 }, { width: 8 }];
  ws.addRow([`${bid.name || `Bid ${bid.id}`}${bid.po_number ? ` · PO ${bid.po_number}` : ''}${bid.buyer ? ` · ${bid.buyer}` : ''}`]).font = { bold: true, size: 13 };
  ws.addRow([]);
  styleHdr(ws.addRow(['SO No.', 'Pallet', 'Part', 'Container barcode', 'Buyer MPN', 'Take', 'Stays', 'Done']));
  for (const r of rows) {
    ws.addRow([r.so_number, `#${r.pallet_seq} ${r.pallet_label}`, r.part, r.barcode, r.mpn_text, r.take, r.left, '☐']);
  }
  const total = ws.addRow(['', '', '', '', 'Total', rows.reduce((s, r) => s + r.take, 0), '', '']);
  total.font = { bold: true };
  await save(workbook, `Pick-list-${(bid.name || `bid-${bid.id}`).replace(/[^\w-]+/g, '_')}.xlsx`);
}
