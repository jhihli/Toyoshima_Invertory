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

export async function exportPickList(bid: Bid, rows: PickRow[]) {
  const ExcelJSMod = (await import('exceljs')).default;
  const workbook = new ExcelJSMod.Workbook();
  const ws = workbook.addWorksheet('Pick list');
  ws.columns = [{ width: 12 }, { width: 18 }, { width: 14 }, { width: 18 }, { width: 34 }, { width: 18 }, { width: 10 }, { width: 10 }, { width: 8 }];
  ws.addRow([`${bid.name || `Bid ${bid.id}`}${bid.po_number ? ` · PO ${bid.po_number}` : ''}${bid.buyer ? ` · ${bid.buyer}` : ''}`]).font = { bold: true, size: 13 };
  ws.addRow([]);
  styleHdr(ws.addRow(['SO No.', 'Pallet', 'Bid line', 'Part', 'Container barcode', 'Buyer MPN', 'Take', 'Stays', 'Done']));
  for (const r of rows) {
    ws.addRow([r.so_number, `#${r.pallet_seq} ${r.pallet_label}`, r.line_number ?? '', r.part, r.barcode, r.mpn_text, r.take, r.left, '☐']);
  }
  const total = ws.addRow(['', '', '', '', '', 'Total', rows.reduce((s, r) => s + r.take, 0), '', '']);
  total.font = { bold: true };
  await save(workbook, `Pick-list-${(bid.name || `bid-${bid.id}`).replace(/[^\w-]+/g, '_')}.xlsx`);
}
