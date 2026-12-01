'use client';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { Badge, Button, Empty, Field, Input, Modal, useToast, thS, tdS } from '@/app/ui/components';
import { apiErrorMessage } from '@/app/lib/api';
import { bidApi, type Bid, type BidDraft, type BidDraftLine } from '@/app/lib/bidApi';
import { exportPickList } from '@/app/lib/bidExcel';
import { useIsMobile } from '@/app/ui/hooks/useIsMobile';
import { ReadingLine, useTick } from '@/app/ui/pallet/ScanProgress';
import {
  BidStatusBadge, ChevronIcon, DownloadIcon, ImageIcon, PlusIcon, RefreshIcon, TrashIcon, TruckIcon,
  fmt, iconBtn, panel,
} from './parts';

const newUid = () => Math.random().toString(36).slice(2, 12);

/** One bid: read → review (match parts, take from containers) → reserve → ship. */
export default function BidDetail({ id }: { id: number }) {
  const router = useRouter();
  const isMobile = useIsMobile();
  const toastFn = useToast();
  const toastRef = useRef(toastFn);
  toastRef.current = toastFn;
  const toast = useCallback((m: string) => toastRef.current(m), []);

  const [bid, setBid] = useState<Bid | null>(null);
  const [missing, setMissing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [shipOpen, setShipOpen] = useState(false);
  const [showImage, setShowImage] = useState(false);
  const saveSeq = useRef(0);

  const load = useCallback(async () => {
    try { setBid(await bidApi.get(id)); } catch { setMissing(true); }
  }, [id]);
  useEffect(() => { load(); }, [load]);

  const reading = bid?.status === 'processing' && !bid.is_stale;
  useTick(!!reading);
  useEffect(() => {
    if (!reading) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [reading, load]);

  // Every edit is sent to the server, which re-matches, re-allocates and re-checks.
  const saveDraft = useCallback(async (draft: BidDraft) => {
    if (!bid) return;
    setBid(b => (b ? { ...b, draft } : b));            // optimistic
    const seq = ++saveSeq.current;
    setSaving(true);
    try {
      const next = await bidApi.saveDraft(bid.id, draft);
      if (seq === saveSeq.current) setBid(next);
    } catch (e) { toast(apiErrorMessage(e) || 'Save failed'); }
    finally { if (seq === saveSeq.current) setSaving(false); }
  }, [bid, toast]);

  const run = async (fn: () => Promise<Bid>, ok: string) => {
    try { setBid(await fn()); toast(ok); } catch (e) { toast(apiErrorMessage(e) || 'Failed'); load(); }
  };

  const saveMeta = async (field: 'name' | 'bid_date' | 'buyer' | 'po_number' | 'note', value: string) => {
    if (!bid || (bid[field] ?? '') === value) return;
    try { setBid(await bidApi.update(bid.id, { [field]: value || (field === 'bid_date' ? null : '') } as any)); }
    catch (e) { toast(apiErrorMessage(e) || 'Save failed'); }
  };

  if (missing) return <div className="page-pad"><Empty label="Bid not found" /></div>;
  if (!bid) return <div className="page-pad"><Empty label="Loading…" /></div>;

  const draft = bid.draft || { total: null, lines: [] };
  const check = bid.check;
  const editable = bid.status === 'ready';
  const canConfirm = editable && !!check && check.errors.length === 0 && !saving;

  const setLine = (uid: string, patch: Partial<BidDraftLine>) =>
    saveDraft({ ...draft, lines: draft.lines.map(l => (l.uid === uid ? { ...l, ...patch } : l)) });
  const addLine = () => {
    const nums = draft.lines.map(l => l.line_number).filter((n): n is number => n != null);
    const line: BidDraftLine = {
      uid: newUid(), line_number: nums.length ? Math.max(...nums) + 1 : null, mpn_text: '', qty: null,
      manufacturer: '', item_group: '', description: '', conflict: '', mpn_alternatives: [],
      part_key: null, part: '', match: '', suggestions: [], alloc_mode: 'auto', allocations: [],
    };
    saveDraft({ ...draft, lines: [...draft.lines, line] });
  };

  const confirm = () => {
    if (!check) return;
    if (!window.confirm(`Take ${fmt(check.sum)} chips (${draft.lines.length} lines) out of stock now?`)) return;
    run(() => bidApi.confirm(bid.id, draft), 'Reserved — chips taken out of stock');
  };

  const actions = (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, justifyContent: isMobile ? 'flex-start' : 'flex-end' }}>
      {bid.status === 'ready' && (
        <Button variant="primary" disabled={!canConfirm} onClick={confirm}
          title={canConfirm ? undefined : 'Fix the problems listed above the lines first'}>
          确认扣库存 / Confirm
        </Button>
      )}
      {(bid.status === 'reserved' || bid.status === 'shipped') && (
        <Button icon={<DownloadIcon />} onClick={() => exportPickList(bid, bid.pick_list || []).catch(() => toast('Export failed'))}>
          拣货单 / Pick list
        </Button>
      )}
      {bid.status === 'reserved' && (
        <>
          <Button variant="primary" icon={<TruckIcon />} onClick={() => setShipOpen(true)}>出货 / Shipped</Button>
          <Button variant="danger" onClick={() => {
            if (window.confirm('Put these chips back into stock? The bid goes back to review.'))
              run(() => bidApi.unreserve(bid.id), 'Released — chips are back in stock');
          }}>取消扣库存 / Release</Button>
        </>
      )}
      {bid.status === 'failed' && (
        <Button onClick={() => saveDraft({ total: null, lines: [] })}>Fill in by hand</Button>
      )}
      {bid.image_url && (
        <Button variant="ghost" icon={<ImageIcon />} onClick={() => setShowImage(true)}>Screenshot</Button>
      )}
      {bid.image_url && (bid.status === 'failed' || bid.status === 'ready' || bid.is_stale) && (
        <Button variant="ghost" icon={<RefreshIcon />} onClick={() => {
          if (bid.status !== 'ready' || window.confirm('Read the screenshot again? Your edits to the lines are replaced.'))
            run(() => bidApi.retry(bid.id), 'Reading again');
        }}>Read again</Button>
      )}
      {['processing', 'ready', 'failed'].includes(bid.status) && (
        <Button variant="danger" onClick={() => {
          if (window.confirm('Discard this bid? Nothing was taken from stock.'))
            run(() => bidApi.discard(bid.id), 'Bid discarded').then(() => router.push('/bids'));
        }}>Discard</Button>
      )}
    </div>
  );

  const locked = bid.status === 'shipped' || bid.status === 'discarded';
  return (
    <div className="fade-in page-pad">
      {/* Header: bid info (editable) + actions */}
      <div style={{ ...panel, padding: isMobile ? 14 : '14px 18px' }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14, alignItems: 'flex-start', justifyContent: 'space-between' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0, flex: '1 1 320px' }}>
            <MetaInput value={bid.name} placeholder="Bid name" disabled={locked}
              onCommit={v => saveMeta('name', v)} style={{ fontSize: 18, height: 38, flex: 1, maxWidth: 420 }} />
            <BidStatusBadge b={bid} />
          </div>
          {actions}
        </div>
        <div style={{
          display: 'grid', gap: 12, marginTop: 14,
          gridTemplateColumns: isMobile ? '1fr 1fr' : 'repeat(4, minmax(0, 1fr))',
        }}>
          <Field label="Bid date"><MetaInput type="date" value={bid.bid_date || ''} disabled={locked} onCommit={v => saveMeta('bid_date', v)} /></Field>
          <Field label="Buyer"><MetaInput value={bid.buyer} placeholder="—" disabled={locked} onCommit={v => saveMeta('buyer', v)} /></Field>
          <Field label="PO #"><MetaInput value={bid.po_number} placeholder="when received" disabled={locked} onCommit={v => saveMeta('po_number', v)} /></Field>
          <Field label={bid.status === 'shipped' ? 'Picked up' : 'Note'}>
            {bid.status === 'shipped'
              ? <div className="num" style={{ height: 36, display: 'flex', alignItems: 'center', fontSize: 13 }}>{bid.shipped_date}</div>
              : <MetaInput value={bid.note} placeholder="—" onCommit={v => saveMeta('note', v)} />}
          </Field>
        </div>
      </div>

      {bid.status === 'processing' && (
        <div style={{ ...panel, marginTop: 16, padding: '18px 18px', fontSize: 13, color: 'var(--ink-2)' }}>
          <div style={{ marginBottom: 6 }}>Reading the screenshot on the office GPU…</div>
          <div style={{ fontSize: 12, color: 'var(--ink-3)' }}><ReadingLine s={bid as any} /></div>
        </div>
      )}
      {bid.status === 'failed' && (
        <div style={{ ...panel, marginTop: 16, padding: '14px 18px', borderColor: '#e4c4bb', background: '#fbf1ee', color: 'var(--err)', fontSize: 13 }}>
          {bid.error || 'Reading failed.'}
        </div>
      )}

      {(bid.status === 'ready' || bid.status === 'reserved' || bid.status === 'shipped' || bid.status === 'discarded') && (
        <div style={{ marginTop: 16 }}>
          <div style={{ minWidth: 0 }}>
            {editable && check && <CheckBar bid={bid} saving={saving} onTotal={t => saveDraft({ ...draft, total: t })} />}
            {editable
              ? <LinesEditor bid={bid} open={open} setOpen={setOpen} setLine={setLine}
                  removeLine={uid => saveDraft({ ...draft, lines: draft.lines.filter(l => l.uid !== uid) })}
                  addLine={addLine} />
              : <ReservedView bid={bid} />}
          </div>
        </div>
      )}

      {bid.image_url && (
        <Modal open={showImage} onClose={() => setShowImage(false)} title="Bid screenshot" width={1100}>
          <Screenshot url={bid.image_url} />
        </Modal>
      )}

      <ShipModal open={shipOpen} bid={bid} onClose={() => setShipOpen(false)}
        onShip={d => run(() => bidApi.ship(bid.id, d), 'Marked as shipped').then(() => setShipOpen(false))} />
    </div>
  );
}

// ─────────────────────────────────────────────────────────── pieces

/** Input that saves on blur / Enter (so a slow save never fights the typing). */
function MetaInput({ value, onCommit, placeholder, type, disabled, style }: {
  value: string; onCommit: (v: string) => void; placeholder?: string; type?: string; disabled?: boolean;
  style?: React.CSSProperties;
}) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  return (
    <Input value={v} onChange={setV} placeholder={placeholder} type={type} disabled={disabled}
      onBlur={() => v !== value && onCommit(v.trim())}
      onKeyDown={e => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }}
      style={{ width: '100%', ...style }} />
  );
}

function CellInput({ value, onCommit, align = 'left', width, mono, invalid }: {
  value: string; onCommit: (v: string) => void; align?: 'left' | 'right'; width?: number | string;
  mono?: boolean; invalid?: boolean;
}) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  return (
    <input value={v} onChange={e => setV(e.target.value)}
      onBlur={() => v !== value && onCommit(v)}
      onKeyDown={e => {
        if (e.key === 'Enter') (e.target as HTMLInputElement).blur();
        if (e.key === 'Escape') setV(value);
      }}
      className={mono ? 'mono num' : 'num'}
      style={{
        width: width ?? '100%', height: 28, padding: '0 7px', borderRadius: 3, fontSize: 12.5,
        border: `1px solid ${invalid ? 'var(--err)' : 'var(--hair-strong)'}`, background: 'var(--surface)',
        color: 'var(--ink)', textAlign: align, outline: 'none', fontFamily: mono ? undefined : 'inherit',
      }} />
  );
}

function CheckBar({ bid, saving, onTotal }: { bid: Bid; saving: boolean; onTotal: (t: number | null) => void }) {
  const check = bid.check!;
  const total = bid.draft?.total ?? null;
  const ok = check.errors.length === 0;
  const totalOk = total == null || total === check.sum;
  return (
    <div style={{
      ...panel, marginBottom: 12, padding: '10px 14px',
      borderColor: ok ? 'var(--accent-border)' : '#e4c4bb', background: ok ? 'var(--accent-light)' : '#fbf1ee',
    }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '6px 16px', fontSize: 13 }}>
        <span style={{ color: ok ? 'var(--accent-2)' : 'var(--err)', fontWeight: 500 }}>
          {ok ? '✓ Ready to confirm' : `${check.errors.length} problem${check.errors.length > 1 ? 's' : ''} to fix`}
        </span>
        <span className="num" style={{ color: 'var(--ink-2)' }}>
          Lines add up to <b>{fmt(check.sum)}</b>
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, color: totalOk ? 'var(--ink-2)' : 'var(--err)' }}>
          TOTAL on screenshot
          <CellInput value={total == null ? '' : String(total)} width={90} align="right" invalid={!totalOk}
            onCommit={v => onTotal(v.trim() === '' ? null : Number(v.replace(/,/g, '')) || 0)} />
          {total != null && (totalOk ? <span style={{ color: 'var(--accent-2)' }}>= ✓</span> : <span>≠</span>)}
        </span>
        {saving && <span style={{ fontSize: 11.5, color: 'var(--ink-3)' }}>checking…</span>}
      </div>
      {(check.errors.length > 0 || check.warnings.length > 0) && (
        <ul style={{ margin: '8px 0 0', paddingLeft: 18, fontSize: 12, lineHeight: 1.6 }}>
          {check.errors.map((e, i) => <li key={`e${i}`} style={{ color: 'var(--err)' }}>{e}</li>)}
          {check.warnings.map((w, i) => <li key={`w${i}`} style={{ color: 'var(--warn-ink)' }}>{w}</li>)}
        </ul>
      )}
    </div>
  );
}

function MatchBadge({ l }: { l: BidDraftLine }) {
  if (!l.part_key) return <Badge tone="err">no match</Badge>;
  if (l.match === 'owner') return <Badge tone="blue">picked</Badge>;
  if (l.match === 'prefix' || l.match === 'near') return <Badge tone="warn">check</Badge>;
  return <Badge tone="ok">{l.match === 'alias' ? 'learned' : 'match'}</Badge>;
}

function LinesEditor({ bid, open, setOpen, setLine, removeLine, addLine }: {
  bid: Bid; open: string | null; setOpen: (u: string | null) => void;
  setLine: (uid: string, patch: Partial<BidDraftLine>) => void;
  removeLine: (uid: string) => void; addLine: () => void;
}) {
  const draft = bid.draft!;
  const check = bid.check!;
  const parts = [...(bid.parts || [])].sort((a, b) => a.part.localeCompare(b.part));
  return (
    <div style={panel}>
      <div className="table-scroll">
        <table style={{ width: '100%', borderCollapse: 'collapse', minWidth: 860 }}>
          <thead>
            <tr>
              <th style={{ ...thS, width: 70 }}>Line</th>
              <th style={{ ...thS, minWidth: 190 }}>Buyer MPN</th>
              <th style={{ ...thS, width: 96, textAlign: 'right' }}>Qty</th>
              <th style={thS}>Our part</th>
              <th style={{ ...thS, textAlign: 'right', whiteSpace: 'nowrap' }}>In stock</th>
              <th style={thS}>Taken from</th>
              <th style={{ ...thS, width: 40 }} />
            </tr>
          </thead>
          <tbody>
            {draft.lines.length === 0 && (
              <tr><td colSpan={7}><Empty label="No lines" sub="Add the bid's lines below." /></td></tr>
            )}
            {draft.lines.map(l => {
              const info = check.lines[l.uid] || { errors: [], in_stock: 0, allocated: 0, yellow: false };
              const isOpen = open === l.uid;
              const bad = info.errors.length > 0;
              const left = new Map(parts.map(p => [p.key, p.available]));
              const suggested = l.suggestions.map(s => ({ value: s.key, label: `${s.part} · ${fmt(left.get(s.key) ?? 0)} left` }));
              const others = parts.filter(p => !l.suggestions.some(s => s.key === p.key))
                .map(p => ({ value: p.key, label: `${p.part} · ${fmt(p.available)} left` }));
              const containers = (l.part_key && bid.containers?.[l.part_key]) || [];
              const pallets = new Set(l.allocations.map(a => containers.find(c => c.checklist_id === a.checklist_id)?.pallet_id)).size;
              return (
                <React.Fragment key={l.uid}>
                  <tr style={{
                    borderBottom: isOpen ? 0 : '1px solid var(--hair)',
                    background: bad ? '#fdf6f4' : info.yellow ? '#fdf9ef' : undefined,
                  }}>
                    <td style={tdS}>
                      <CellInput value={l.line_number == null ? '' : String(l.line_number)} width={56}
                        onCommit={v => setLine(l.uid, { line_number: v.trim() === '' ? null : Number(v) || null })} />
                    </td>
                    <td style={tdS}>
                      <CellInput value={l.mpn_text} mono invalid={!l.mpn_text} width={180}
                        onCommit={v => setLine(l.uid, { mpn_text: v, match: '', part_key: null, alloc_mode: 'auto' })} />
                      {(l.manufacturer || l.item_group) && (
                        <div style={{ fontSize: 11, color: 'var(--ink-3)', marginTop: 3 }}>{[l.manufacturer, l.item_group].filter(Boolean).join(' · ')}</div>
                      )}
                      {l.conflict && <div style={{ fontSize: 11, color: 'var(--warn-ink)', marginTop: 3 }}>⚠ {l.conflict}</div>}
                    </td>
                    <td style={{ ...tdS, textAlign: 'right' }}>
                      <CellInput value={l.qty == null ? '' : String(l.qty)} align="right" width={84} invalid={!l.qty}
                        onCommit={v => setLine(l.uid, { qty: Number(v.replace(/,/g, '')) || null, alloc_mode: 'auto' })} />
                    </td>
                    <td style={tdS}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                        <select value={l.part_key || ''} className="mono"
                          onChange={e => setLine(l.uid, e.target.value
                            ? { part_key: e.target.value, match: 'owner', alloc_mode: 'auto', allocations: [] }
                            : { part_key: null, match: '', alloc_mode: 'auto' })}
                          style={{
                            height: 28, fontSize: 12, borderRadius: 3, padding: '0 6px', width: 210,
                            border: `1px solid ${l.part_key ? 'var(--hair-strong)' : 'var(--err)'}`, background: 'var(--surface)', color: 'var(--ink)',
                          }}>
                          <option value="">— pick a part —</option>
                          {suggested.length > 0 && (
                            <optgroup label="Closest">{suggested.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}</optgroup>
                          )}
                          <optgroup label="All parts">{others.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}</optgroup>
                        </select>
                        <MatchBadge l={l} />
                      </div>
                    </td>
                    <td style={{ ...tdS, textAlign: 'right', color: info.in_stock < (l.qty || 0) ? 'var(--err)' : 'var(--ink-2)' }} className="num">
                      {l.part_key ? fmt(info.in_stock) : '—'}
                    </td>
                    <td style={tdS}>
                      {l.part_key ? (
                        <button onClick={() => setOpen(isOpen ? null : l.uid)} style={{
                          display: 'inline-flex', alignItems: 'center', gap: 6, background: 'none', border: 0, cursor: 'pointer',
                          padding: 0, fontSize: 12.5, color: info.allocated === l.qty ? 'var(--ink-2)' : 'var(--err)', fontFamily: 'inherit',
                          whiteSpace: 'nowrap',
                        }}>
                          <ChevronIcon open={isOpen} />
                          <span className="num">{fmt(info.allocated)} / {fmt(l.qty)}</span>
                          <span style={{ color: 'var(--ink-3)' }} title={`${pallets} pallet${pallets === 1 ? '' : 's'}`}>· {l.allocations.length} container{l.allocations.length === 1 ? '' : 's'}</span>
                          {l.alloc_mode === 'manual' && <Badge tone="blue">manual</Badge>}
                        </button>
                      ) : <span style={{ color: 'var(--ink-4)' }}>—</span>}
                      {info.errors.map((e, i) => <div key={i} style={{ fontSize: 11, color: 'var(--err)', marginTop: 3 }}>{e}</div>)}
                    </td>
                    <td style={{ ...tdS, textAlign: 'right' }}>
                      <button style={{ ...iconBtn, color: 'var(--err)' }} title="Remove line" onClick={() => removeLine(l.uid)}><TrashIcon /></button>
                    </td>
                  </tr>
                  {isOpen && l.part_key && (
                    <tr style={{ borderBottom: '1px solid var(--hair)' }}>
                      <td colSpan={7} style={{ padding: '0 14px 12px 84px' }}>
                        <AllocationEditor line={l} containers={containers} draft={draft}
                          onChange={allocations => setLine(l.uid, { allocations, alloc_mode: 'manual' })}
                          onAuto={() => setLine(l.uid, { alloc_mode: 'auto', allocations: [] })} />
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
      <div style={{ padding: '10px 14px', borderTop: '1px solid var(--hair)' }}>
        <Button size="sm" variant="ghost" icon={<PlusIcon />} onClick={addLine}>Add line</Button>
      </div>
    </div>
  );
}

function AllocationEditor({ line, containers, draft, onChange, onAuto }: {
  line: BidDraftLine; containers: NonNullable<Bid['containers']>[string]; draft: BidDraft;
  onChange: (a: { checklist_id: number; qty: number }[]) => void; onAuto: () => void;
}) {
  const take = new Map(line.allocations.map(a => [a.checklist_id, a.qty]));
  // What other lines of this draft already take from each container.
  const others = new Map<number, number>();
  for (const l of draft.lines) if (l.uid !== line.uid) for (const a of l.allocations) others.set(a.checklist_id, (others.get(a.checklist_id) || 0) + a.qty);
  const [all, setAll] = useState(false);
  const usable = containers.filter(c => c.available > 0 || take.has(c.checklist_id));
  const lastTaken = usable.reduce((m, c, i) => (take.has(c.checklist_id) ? i : m), -1);
  const rows = all ? usable : usable.slice(0, Math.max(lastTaken + 1 + 3, 5));
  const hidden = usable.length - rows.length;
  const set = (cid: number, v: string) => {
    const q = Math.max(0, Math.floor(Number(v.replace(/,/g, '')) || 0));
    const next = new Map(take);
    if (q > 0) next.set(cid, q); else next.delete(cid);
    onChange(Array.from(next, ([checklist_id, qty]) => ({ checklist_id, qty })));
  };
  const th: React.CSSProperties = { ...thS, padding: '6px 10px', fontSize: 10.5 };
  const td: React.CSSProperties = { ...tdS, padding: '4px 10px', fontSize: 12 };
  return (
    <div style={{ border: '1px solid var(--hair)', borderRadius: 3, background: 'var(--bg)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 10px', fontSize: 12, color: 'var(--ink-3)', flexWrap: 'wrap' }}>
        <span>Oldest order first. Type how many to take from a container to change it.</span>
        <div style={{ flex: 1 }} />
        {line.alloc_mode === 'manual' && <Button size="sm" variant="ghost" onClick={onAuto}>Reset to first-in-first-out</Button>}
      </div>
      {rows.length === 0 ? (
        <div style={{ padding: '6px 10px 12px', fontSize: 12, color: 'var(--err)' }}>No stock left for this part.</div>
      ) : (
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr>
              <th style={th}>SO</th><th style={th}>Pallet</th><th style={th}>Container</th>
              <th style={{ ...th, textAlign: 'right' }}>Available</th>
              <th style={{ ...th, textAlign: 'right', width: 100 }}>Take</th>
              <th style={{ ...th, textAlign: 'right' }}>Stays</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(c => {
              const t = take.get(c.checklist_id) || 0;
              const avail = c.available - (others.get(c.checklist_id) || 0);
              return (
                <tr key={c.checklist_id} style={{ borderTop: '1px solid var(--hair)', background: t ? 'var(--accent-light)' : undefined }}>
                  <td style={td} className="mono">{c.so_number}</td>
                  <td style={td}>#{c.pallet_seq} <span style={{ color: 'var(--ink-3)' }}>{c.pallet_label}</span></td>
                  <td style={{ ...td, color: 'var(--ink-2)' }} className="mono">{c.barcode}</td>
                  <td style={{ ...td, textAlign: 'right' }} className="num">{fmt(avail)}</td>
                  <td style={{ ...td, textAlign: 'right' }}>
                    <CellInput value={t ? String(t) : ''} align="right" width={80} invalid={t > avail}
                      onCommit={v => set(c.checklist_id, v)} />
                  </td>
                  <td style={{ ...td, textAlign: 'right', color: 'var(--ink-3)' }} className="num">{fmt(Math.max(0, avail - t))}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {(hidden > 0 || all) && (
        <div style={{ padding: '6px 10px 8px', borderTop: '1px solid var(--hair)' }}>
          <Button size="sm" variant="ghost" onClick={() => setAll(a => !a)}>
            {all ? 'Show fewer' : `Show ${hidden} more container${hidden === 1 ? '' : 's'}`}
          </Button>
        </div>
      )}
    </div>
  );
}

function ReservedView({ bid }: { bid: Bid }) {
  const lines = bid.draft?.lines || [];
  const pick = bid.pick_list || [];
  // Floor order, one block per pallet: the picker walks pallet by pallet.
  const groups: { key: string; so: string; seq: number; label: string; take: number; rows: typeof pick }[] = [];
  for (const r of pick) {
    const key = `${r.so_number}#${r.pallet_seq}`;
    let g = groups[groups.length - 1];
    if (!g || g.key !== key) { g = { key, so: r.so_number, seq: r.pallet_seq, label: r.pallet_label, take: 0, rows: [] }; groups.push(g); }
    g.rows.push(r);
    g.take += r.take;
  }
  return (
    <>
      <div style={panel}>
        <div style={{ padding: '10px 14px', borderBottom: '1px solid var(--hair)', fontSize: 12, color: 'var(--ink-3)', display: 'flex', gap: 12, flexWrap: 'wrap' }}>
          <span>{lines.length} lines · <b className="num" style={{ color: 'var(--ink)' }}>{fmt(bid.total_qty)}</b> chips</span>
          {bid.reserved_at && <span>reserved {bid.reserved_at.slice(0, 10)}</span>}
        </div>
        <div className="table-scroll">
          <table style={{ width: '100%', borderCollapse: 'collapse', minWidth: 560 }}>
            <thead><tr>
              <th style={thS}>Line</th><th style={thS}>Buyer MPN</th><th style={thS}>Our part</th>
              <th style={{ ...thS, textAlign: 'right' }}>Qty</th>
            </tr></thead>
            <tbody>
              {lines.map(l => (
                <tr key={l.uid} style={{ borderTop: '1px solid var(--hair)' }}>
                  <td style={tdS} className="num">{l.line_number ?? '—'}</td>
                  <td style={tdS} className="mono">{l.mpn_text}</td>
                  <td style={{ ...tdS, color: 'var(--ink-2)' }} className="mono">{l.part}</td>
                  <td style={{ ...tdS, textAlign: 'right' }} className="num">{fmt(l.qty)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div style={{ margin: '18px 0 8px', fontSize: 11, letterSpacing: '0.08em', textTransform: 'uppercase', color: 'var(--ink-3)' }}>
        拣货单 Pick list — {pick.length} containers on {groups.length} pallets
      </div>
      <div style={panel}>
        <div className="table-scroll">
          <table style={{ width: '100%', borderCollapse: 'collapse', minWidth: 720 }}>
            <thead><tr>
              <th style={thS}>Container</th><th style={thS}>Part</th>
              <th style={{ ...thS, textAlign: 'right' }}>Take</th><th style={{ ...thS, textAlign: 'right' }}>Stays</th>
            </tr></thead>
            <tbody>
              {groups.map(g => (
                <React.Fragment key={g.key}>
                  <tr style={{ background: 'var(--surface-2)', borderTop: '1px solid var(--hair)' }}>
                    <td colSpan={2} style={{ ...tdS, fontSize: 12 }}>
                      <span className="mono">{g.so}</span>
                      <span style={{ color: 'var(--ink-3)' }}> · Pallet #{g.seq} {g.label}</span>
                    </td>
                    <td style={{ ...tdS, textAlign: 'right', fontSize: 12, color: 'var(--ink-3)' }} className="num">{fmt(g.take)}</td>
                    <td style={{ ...tdS, fontSize: 12, color: 'var(--ink-3)', textAlign: 'right' }}>{g.rows.length} container{g.rows.length === 1 ? '' : 's'}</td>
                  </tr>
                  {g.rows.map((r, i) => (
                    <tr key={i} style={{ borderTop: '1px solid var(--hair)' }}>
                      <td style={{ ...tdS, color: 'var(--ink-2)', paddingLeft: 26 }} className="mono">{r.barcode}</td>
                      <td style={tdS} className="mono">{r.part}</td>
                      <td style={{ ...tdS, textAlign: 'right', fontWeight: 500 }} className="num">{fmt(r.take)}</td>
                      <td style={{ ...tdS, textAlign: 'right', color: r.left ? 'var(--warn)' : 'var(--ink-4)' }} className="num">
                        {r.left ? `${fmt(r.left)} stay` : 'empty'}
                      </td>
                    </tr>
                  ))}
                </React.Fragment>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}

function Screenshot({ url }: { url: string }) {
  return (
    <a href={url} target="_blank" rel="noreferrer" title="Open full size"
      style={{ display: 'block', ...panel, padding: 6 }}>
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={url} alt="Bid screenshot" style={{ width: '100%', display: 'block', borderRadius: 2 }} />
      <div style={{ fontSize: 11, color: 'var(--ink-3)', padding: '6px 2px 0' }}>Click to open full size in a new tab</div>
    </a>
  );
}

function ShipModal({ open, bid, onClose, onShip }: {
  open: boolean; bid: Bid; onClose: () => void;
  onShip: (d: { shipped_date: string; buyer: string; po_number: string }) => void;
}) {
  const [date, setDate] = useState('');
  const [buyer, setBuyer] = useState('');
  const [po, setPo] = useState('');
  useEffect(() => {
    if (!open) return;
    setDate(new Date().toISOString().slice(0, 10));
    setBuyer(bid.buyer);
    setPo(bid.po_number);
  }, [open, bid.buyer, bid.po_number]);
  return (
    <Modal open={open} onClose={onClose} title="出货 · Buyer picked up" width={440}
      footer={<>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!date} onClick={() => onShip({ shipped_date: date, buyer, po_number: po })}>Mark shipped</Button>
      </>}>
      <div style={{ display: 'grid', gap: 14 }}>
        <Field label="Pick-up date"><Input type="date" value={date} onChange={setDate} /></Field>
        <Field label="Buyer"><Input value={buyer} onChange={setBuyer} /></Field>
        <Field label="PO #"><Input value={po} onChange={setPo} /></Field>
        <div style={{ fontSize: 12, color: 'var(--ink-3)', lineHeight: 1.5 }}>
          The chips already left stock when the bid was confirmed. After this the bid is final and can no longer be released.
        </div>
      </div>
    </Modal>
  );
}
