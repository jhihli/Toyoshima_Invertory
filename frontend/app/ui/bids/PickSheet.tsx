'use client';
import React, { useState } from 'react';
import type { Bid, PickRow, SheetLine } from '@/app/lib/bidApi';
import { byPart } from '@/app/lib/bidExcel';
import { fmt } from './parts';

/**
 * The confirmed bid's pick list, drawn like the Excel file it downloads as: column letters, row
 * numbers, the blue header, and sheet tabs at the bottom ("Bid lines" / "Containers"). Same
 * highlights as the file: green = quantity to take, red "Sold out", yellow = part number to
 * check, orange = a tray taken only in part. English, like the final Excel.
 */

const GRID = '#d6d6d6';
const HEAD_BG = '#156082';
const LETTER_BG = '#f3f3f3';
const YELLOW = '#fdf3d6';
const SUBTOTAL_BG = '#f0ede8';
const GREEN = '#1f6b3a';
const RED = '#c0392b';
const ORANGE = '#d35400';
const NOTE = '#b45309';

type Cell = { v: React.ReactNode; num?: boolean; style?: React.CSSProperties };
/** first / last: the row opens / closes a part's frame (a part = its rows, subtotal included). */
type Row = { cells: Cell[]; bg?: string; bold?: boolean; head?: boolean; first?: boolean; last?: boolean; tall?: boolean };
const FRAME = '2px solid #156082';

const cellBase: React.CSSProperties = {
  border: `1px solid ${GRID}`, padding: '4px 8px', fontSize: 12, lineHeight: 1.45,
  fontFamily: 'Calibri, "Segoe UI", Arial, sans-serif', verticalAlign: 'top', whiteSpace: 'nowrap',
};

function Grid({ widths, rows }: { widths: number[]; rows: Row[] }) {
  const letters = widths.map((_, i) => String.fromCharCode(65 + i));
  return (
    <div className="table-scroll" style={{ background: '#fff' }}>
      <table style={{ borderCollapse: 'collapse', tableLayout: 'fixed', width: widths.reduce((a, b) => a + b, 36) }}>
        <colgroup>
          <col style={{ width: 36 }} />
          {widths.map((w, i) => <col key={i} style={{ width: w }} />)}
        </colgroup>
        <thead>
          <tr>
            <th style={{ ...cellBase, background: LETTER_BG, color: '#6b6760', fontWeight: 400, textAlign: 'center', padding: '2px 0' }} />
            {letters.map(l => (
              <th key={l} style={{ ...cellBase, background: LETTER_BG, color: '#6b6760', fontWeight: 400, textAlign: 'center', padding: '2px 0' }}>{l}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              <td style={{ ...cellBase, background: LETTER_BG, color: '#6b6760', textAlign: 'center', padding: '4px 0' }}>{i + 1}</td>
              {r.cells.map((c, j) => (
                <td key={j} style={{
                  ...cellBase,
                  ...(r.tall ? { padding: '10px 8px', verticalAlign: 'middle' } : {}),
                  ...(r.first ? { borderTop: FRAME } : {}),
                  ...(r.last ? { borderBottom: FRAME } : {}),
                  ...((r.first !== undefined || r.last !== undefined) && j === 0 ? { borderLeft: FRAME } : {}),
                  ...((r.first !== undefined || r.last !== undefined) && j === r.cells.length - 1 ? { borderRight: FRAME } : {}),
                  background: r.head ? HEAD_BG : r.bg,
                  color: r.head ? '#fff' : undefined,
                  fontWeight: r.head || r.bold ? 700 : 400,
                  textAlign: c.num ? 'right' : 'left',
                  fontVariantNumeric: 'tabular-nums',
                  ...c.style,
                }}>{c.v}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const n = (v: number | null | undefined): Cell => ({ v: v == null ? '' : fmt(v), num: true });
const take = (v: number): Cell => ({ v: fmt(v), num: true, style: { color: GREEN, fontWeight: 700 } });
const blank = (k: number): Cell[] => Array.from({ length: k }, () => ({ v: '' }));

function reason(buyer: string, ours: string) {
  const b = buyer.trim().toUpperCase(), o = ours.trim().toUpperCase();
  if (b === o) return 'the screenshot was read two ways — check it against the screenshot';
  if (b.startsWith(o)) return `→ our part ${ours} (the buyer adds ${buyer.trim().slice(ours.trim().length)})`;
  if (o.startsWith(b)) return `→ our part ${ours} (ours adds ${ours.trim().slice(buyer.trim().length)})`;
  return `→ our part ${ours} (spelled differently — check)`;
}

const pallets = (ps: { seq: number; label: string }[]) => ps.map(p => `#${p.seq}`).join(', ');

function linesRows(sheet: SheetLine[]): Row[] {
  const rows: Row[] = [{
    head: true,
    cells: ['MPN', 'Manufacturer', 'Take from SO', 'Pallets', 'Qty to take', 'SO stock before', 'SO stock after',
      'Total stock before', 'Total stock after'].map(v => ({ v, style: { whiteSpace: 'normal' } })),
  }];
  let grand = 0;
  for (const l of sheet) {
    const gs = l.groups.length ? l.groups : [{ so_number: '—', take: 0, pallets: [], so_before: null, so_after: null }];
    const span = gs.length + (gs.length > 1 ? 1 : 0);          // rows in this part's frame
    gs.forEach((g, k) => {
      const soldOut = k === 0 && l.total_after === 0;
      rows.push({
        tall: true, first: k === 0, last: k === span - 1,
        bg: l.yellow ? YELLOW : undefined,
        cells: [
          { v: k === 0 ? l.mpn_text : '' }, { v: k === 0 ? l.manufacturer : '' },
          { v: g.so_number }, { v: pallets(g.pallets), style: { whiteSpace: 'normal' } },
          take(g.take), n(g.so_before), n(g.so_after),
          k === 0 ? n(l.total_before) : { v: '' },
          k === 0
            ? (soldOut ? { v: 'Sold out', num: true, style: { color: RED, fontWeight: 700 } } : n(l.total_after))
            : { v: '' },
        ],
      });
    });
    if (gs.length > 1) {
      rows.push({ bg: SUBTOTAL_BG, bold: true, first: false, last: true, cells: [...blank(2), { v: 'Subtotal' }, { v: '' }, { v: fmt(l.take), num: true }, ...blank(4)] });
    }
    grand += l.take;
  }
  rows.push({ bold: true, cells: [{ v: 'Total' }, ...blank(3), { v: fmt(grand), num: true }, ...blank(4)] });
  return rows;
}

function containerRows(pick: PickRow[], sheet: SheetLine[]): Row[] {
  const rows: Row[] = [{
    head: true,
    cells: ['SO No.', 'Pallet', 'Our part', 'Container', 'Buyer MPN', 'In container', 'Take', 'Left in container', '✓']
      .map(v => ({ v, style: { whiteSpace: 'normal' } })),
  }];
  for (const group of byPart(pick, sheet)) group.forEach((r, k) => {
    rows.push({
      first: k === 0, last: k === group.length - 1,
      cells: [
        { v: r.so_number }, { v: `#${r.pallet_seq} ${r.pallet_label}` }, { v: r.part }, { v: r.barcode },
        { v: r.mpn_text }, n(r.left + r.take), take(r.take),
        { v: fmt(r.left), num: true, style: r.left > 0 ? { color: ORANGE, fontWeight: 700 } : undefined },
        { v: '☐', style: { textAlign: 'center' } },
      ],
    });
  });
  rows.push({ bold: true, cells: [...blank(4), { v: 'Total' }, { v: '' }, { v: fmt(pick.reduce((t, r) => t + r.take, 0)), num: true }, ...blank(2)] });
  return rows;
}

export default function PickSheet({ bid }: { bid: Bid }) {
  const [tab, setTab] = useState<'lines' | 'containers'>('lines');
  const sheet = bid.sheet || [];
  const pick = bid.pick_list || [];
  const palletCount = new Set(pick.map(r => `${r.so_number}#${r.pallet_seq}`)).size;
  const yellow = sheet.filter(l => l.yellow);

  return (
    <div style={{ border: `1px solid ${GRID}`, borderRadius: 3, background: '#fff', overflow: 'hidden' }}>
      {/* title bar, like the top of the workbook */}
      <div style={{
        display: 'flex', alignItems: 'center', gap: 10, padding: '7px 12px', background: '#217346', color: '#fff',
        fontSize: 12.5, fontFamily: 'Calibri, "Segoe UI", Arial, sans-serif',
      }}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
          <rect x="3" y="3" width="18" height="18" rx="2" /><path d="M3 9h18M3 15h18M9 3v18M15 3v18" />
        </svg>
        <b>Pick list</b>
        <span style={{ opacity: 0.85 }}>{pick.length} containers on {palletCount} pallets · {fmt(sheet.reduce((t, l) => t + l.take, 0))} chips</span>
      </div>

      {tab === 'lines' ? (
        <>
          <Grid widths={[150, 100, 118, 200, 80, 96, 96, 104, 104]} rows={linesRows(sheet)} />
          <div style={{ padding: '10px 12px', fontSize: 12, lineHeight: 1.7, borderTop: `1px solid ${GRID}`, fontFamily: 'Calibri, "Segoe UI", Arial, sans-serif' }}>
            <b>Legend: </b>
            <span style={{ color: GREEN, fontWeight: 700 }}>Qty to take</span> (green) = quantity to pick
            {'   ·   '}<span style={{ color: RED, fontWeight: 700 }}>Sold out</span> = no stock of this part left
            {'   ·   '}<span style={{ background: YELLOW, padding: '0 4px', color: NOTE, fontWeight: 700 }}>Yellow row</span> = the buyer&apos;s part number differs slightly from ours — check it
            {yellow.map((l, i) => (
              <div key={i} style={{ paddingLeft: 12 }}>
                • <b>{l.mpn_text}</b> <span style={{ color: NOTE }}>{reason(l.mpn_text, l.part)}</span>
              </div>
            ))}
          </div>
        </>
      ) : (
        <>
          <Grid widths={[118, 140, 130, 236, 140, 84, 64, 104, 32]} rows={containerRows(pick, sheet)} />
          <div style={{ padding: '10px 12px', fontSize: 12, borderTop: `1px solid ${GRID}`, fontFamily: 'Calibri, "Segoe UI", Arial, sans-serif' }}>
            <b>Legend: </b>
            <span style={{ color: GREEN, fontWeight: 700 }}>Take</span> (green) = quantity to pick from this container
            {'   ·   '}<span style={{ color: ORANGE, fontWeight: 700 }}>Left in container</span> (orange) = only part of the tray goes: count it out, the rest stays in the tray
          </div>
        </>
      )}

      {/* sheet tabs, like Excel's bottom bar */}
      <div style={{ display: 'flex', alignItems: 'flex-end', gap: 2, padding: '0 8px', background: LETTER_BG, borderTop: `1px solid ${GRID}` }}>
        {([['lines', 'Bid lines'], ['containers', 'Containers']] as const).map(([k, label]) => {
          const on = tab === k;
          return (
            <button key={k} onClick={() => setTab(k)} style={{
              border: `1px solid ${on ? GRID : 'transparent'}`, borderTop: 0, background: on ? '#fff' : 'transparent',
              color: on ? '#217346' : '#444', fontWeight: on ? 700 : 400, padding: '6px 16px', fontSize: 12.5,
              cursor: 'pointer', borderBottom: on ? '3px solid #217346' : '3px solid transparent', marginTop: -1,
              fontFamily: 'Calibri, "Segoe UI", Arial, sans-serif',
            }}>{label}</button>
          );
        })}
      </div>
    </div>
  );
}
