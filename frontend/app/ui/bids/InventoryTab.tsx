'use client';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button, Empty, Input, useToast, thS, tdS } from '@/app/ui/components';
import { bidApi, type Container, type StockPart } from '@/app/lib/bidApi';
import { exportRemainingStock, exportStockLedger } from '@/app/lib/bidExcel';
import { useIsMobile } from '@/app/ui/hooks/useIsMobile';
import { ChevronIcon, DownloadIcon, SearchIcon, Stat, fmt, panel } from './parts';

type Row = StockPart & { soIds: Set<number> | null };   // soIds: only these orders (SO filter)

/** Harvested chip stock per part: harvested / reserved / shipped / still for sale. */
export default function InventoryTab() {
  const toastFn = useToast();
  const toastRef = useRef(toastFn);
  toastRef.current = toastFn;
  const m = useIsMobile(768);          // phone: part, reserved, available only
  const [parts, setParts] = useState<StockPart[] | null>(null);
  const [q, setQ] = useState('');
  const [onlyLeft, setOnlyLeft] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [containers, setContainers] = useState<Record<string, Container[]>>({});

  const load = useCallback(async () => {
    try { setParts(await bidApi.inventory()); } catch { toastRef.current('Failed to load stock'); setParts([]); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const toggle = async (key: string) => {
    if (open === key) { setOpen(null); return; }
    setOpen(key);
    if (!containers[key]) {
      try {
        const p = await bidApi.part(key);
        setContainers(c => ({ ...c, [key]: p.containers }));
      } catch { toastRef.current('Failed to load containers'); }
    }
  };

  // The filter matches a part, a manufacturer or an SO number. A row found only through its
  // SOs shows just those orders' numbers (and containers), so "S05-000617" reads as that order's stock.
  const shown = useMemo(() => {
    const k = q.trim().toUpperCase();
    const rows: Row[] = [];
    for (const p of parts || []) {
      let r: Row | null = null;
      if (!k || p.part.toUpperCase().includes(k) || p.manufacturer.toUpperCase().includes(k)) r = { ...p, soIds: null };
      else {
        const sos = p.sos.filter(s => s.so_number.toUpperCase().includes(k));
        if (sos.length) {
          const sum = (f: 'harvested' | 'reserved' | 'shipped' | 'available' | 'containers') => sos.reduce((t, s) => t + s[f], 0);
          r = { ...p, sos, harvested: sum('harvested'), reserved: sum('reserved'), shipped: sum('shipped'),
                available: sum('available'), containers: sum('containers'), soIds: new Set(sos.map(s => s.so_id)) };
        }
      }
      if (r && (!onlyLeft || r.available > 0)) rows.push(r);
    }
    return rows;
  }, [parts, q, onlyLeft]);

  // With a filter or "only stock left" the totals are the shown rows' (e.g. one order's stock); without, every part.
  const totRows: StockPart[] = q.trim() || onlyLeft ? shown : (parts || []);
  const tot = (f: keyof Pick<StockPart, 'harvested' | 'reserved' | 'shipped' | 'available'>) =>
    totRows.reduce((s, p) => s + p[f], 0);

  return (
    <>
      <div style={{ ...panel, display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))' }}>
        <Stat label="Parts" value={parts ? totRows.length : '—'} />
        <Stat label="Harvested 已拆" value={parts ? fmt(tot('harvested')) : '—'} />
        <Stat label="Reserved 已扣" value={parts ? fmt(tot('reserved')) : '—'} tone="warn" />
        <Stat label="Shipped 已出货" value={parts ? fmt(tot('shipped')) : '—'} />
        <Stat label="Available 剩余" value={parts ? fmt(tot('available')) : '—'} tone="ok" />
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', margin: '16px 0 10px' }}>
        <Input value={q} onChange={setQ} placeholder="Filter by part, manufacturer or SO…" icon={<SearchIcon />}
          size="sm" style={{ flex: '1 1 200px', maxWidth: 300 }} />
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--ink-2)', cursor: 'pointer' }}>
          <input type="checkbox" checked={onlyLeft} onChange={e => setOnlyLeft(e.target.checked)} />
          Only parts with stock left
        </label>
        <div style={{ flex: 1 }} />
        <Button size="sm" icon={<DownloadIcon />} disabled={!parts?.length}
          onClick={() => bidApi.ledger().then(exportStockLedger).catch(e => { console.error('export failed', e); toastRef.current('Export failed'); })}
          title="Every part: harvested, what each bid took (oldest first), available now">
          导出库存台账 / Stock ledger
        </Button>
        <Button size="sm" icon={<DownloadIcon />} disabled={!parts?.some(p => p.available > 0)}
          onClick={() => parts && exportRemainingStock(parts).catch(e => { console.error('export failed', e); toastRef.current('Export failed'); })}
          title="Bid_Template_Chip format, Quantity = chips still for sale (plus a per-SO sheet)">
          导出剩余库存 / Export remaining
        </Button>
      </div>

      <div style={panel}>
        <div className="table-scroll">
          <table style={{ width: '100%', borderCollapse: 'collapse', minWidth: m ? 0 : 820 }}>
            <thead>
              <tr>
                <th style={{ ...thS, width: 28, padding: '10px 0 10px 14px' }} />
                <th style={thS}>Part</th>
                {!m && <th style={thS}>Manufacturer</th>}
                {!m && <th style={thS}>Item group</th>}
                {!m && <th style={{ ...thS, textAlign: 'right' }}>Harvested</th>}
                <th style={{ ...thS, textAlign: 'right' }}>Reserved</th>
                {!m && <th style={{ ...thS, textAlign: 'right' }}>Shipped</th>}
                <th style={{ ...thS, textAlign: 'right' }}>Available</th>
                {!m && <th style={thS}>Orders</th>}
              </tr>
            </thead>
            <tbody>
              {parts == null && <tr><td colSpan={9}><Empty label="Loading…" /></td></tr>}
              {parts && shown.length === 0 && (
                <tr><td colSpan={9}><Empty label={parts.length ? 'Nothing matches' : 'No harvested chips yet'}
                  sub={parts.length ? undefined : 'Stock comes from checklist lines that name a chip (MSFT orders).'} /></td></tr>
              )}
              {shown.map(p => {
                const isOpen = open === p.key;
                return (
                  <React.Fragment key={p.key}>
                    <tr onClick={() => toggle(p.key)} style={{ borderBottom: '1px solid var(--hair)', cursor: 'pointer', background: isOpen ? 'var(--surface-2)' : undefined }}>
                      <td style={{ ...tdS, padding: '6px 0 6px 14px', color: 'var(--ink-3)' }}><ChevronIcon open={isOpen} /></td>
                      <td style={{ ...tdS, fontSize: 13 }} className="mono">{p.part}</td>
                      {!m && <td style={tdS}>{p.manufacturer || <span style={{ color: 'var(--ink-4)' }}>—</span>}</td>}
                      {!m && <td style={tdS}>{p.item_group || <span style={{ color: 'var(--ink-4)' }}>—</span>}</td>}
                      {!m && <td style={{ ...tdS, textAlign: 'right' }} className="num">{fmt(p.harvested)}</td>}
                      <td style={{ ...tdS, textAlign: 'right', color: p.reserved ? 'var(--warn)' : 'var(--ink-4)' }} className="num">{fmt(p.reserved)}</td>
                      {!m && <td style={{ ...tdS, textAlign: 'right', color: p.shipped ? 'var(--ink-2)' : 'var(--ink-4)' }} className="num">{fmt(p.shipped)}</td>}
                      <td style={{ ...tdS, textAlign: 'right', fontWeight: 500, color: p.available ? 'var(--accent-2)' : 'var(--ink-4)' }} className="num">{fmt(p.available)}</td>
                      {!m && <td style={{ ...tdS, color: 'var(--ink-3)', fontSize: 12 }}>{p.sos.map(s => s.so_number).join(', ')}</td>}
                    </tr>
                    {isOpen && (
                      <tr style={{ borderBottom: '1px solid var(--hair)' }}>
                        <td />
                        <td colSpan={m ? 3 : 8} style={{ padding: '8px 14px 14px' }}>
                          <ContainerTable rows={containers[p.key]?.filter(c => (!p.soIds || p.soIds.has(c.so_id)) && (!onlyLeft || c.available > 0))} />
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}

function ContainerTable({ rows }: { rows: Container[] | undefined }) {
  if (!rows) return <div style={{ fontSize: 12, color: 'var(--ink-3)' }}>Loading containers…</div>;
  const th: React.CSSProperties = { ...thS, padding: '6px 10px', fontSize: 10.5 };
  const td: React.CSSProperties = { ...tdS, padding: '5px 10px', fontSize: 12 };
  return (
    <div style={{ border: '1px solid var(--hair)', borderRadius: 3, background: 'var(--bg)' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse' }}>
        <thead>
          <tr>
            <th style={th}>SO</th><th style={th}>Pallet</th><th style={th}>Container</th>
            <th style={{ ...th, textAlign: 'right' }}>Qty</th>
            <th style={{ ...th, textAlign: 'right' }}>In bids</th>
            <th style={{ ...th, textAlign: 'right' }}>Available</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(c => (
            <tr key={c.checklist_id} style={{ borderTop: '1px solid var(--hair)' }}>
              <td style={td} className="mono">{c.so_number}</td>
              <td style={td}>#{c.pallet_seq} <span style={{ color: 'var(--ink-3)' }}>{c.pallet_label}</span></td>
              <td style={{ ...td, color: 'var(--ink-2)' }} className="mono">{c.barcode}</td>
              <td style={{ ...td, textAlign: 'right' }} className="num">{fmt(c.qty)}</td>
              <td style={{ ...td, textAlign: 'right', color: c.sold ? 'var(--warn)' : 'var(--ink-4)' }} className="num">{fmt(c.sold)}</td>
              <td style={{ ...td, textAlign: 'right', color: c.available ? 'var(--accent-2)' : 'var(--ink-4)' }} className="num">{fmt(c.available)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
