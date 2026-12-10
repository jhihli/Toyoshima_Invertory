'use client';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Modal, Button, Badge, useToast } from '@/app/ui/components';
import { apiErrorMessage, apiGet } from '@/app/lib/api';
import { useIsMobile } from '@/app/ui/hooks/useIsMobile';
import {
  scanApi, type ChecklistScan, type ScanDraft, type DraftMpn, type DraftLine, type ScanOverrides, type ScanCheck,
} from '@/app/lib/checklistScanApi';

/**
 * Review one checklist photo: the photo beside (desktop) or above (phone) the server's
 * draft. Yellow = the reader or matcher isn't sure; red = something won't add up or can't
 * be applied. Choices (tick a chip addition, use the sheet's value, keep a board count,
 * delete an empty trailing row) are flipped in the draft; content edits (a part number,
 * a qty, a capacity class, which MPN a header means) are sent back as overrides and the
 * server rebuilds the draft, so plans are only ever derived on the server. The
 * reconciliation shown is Pallet.checklist_check() run on the would-be state.
 */

const YELLOW = '#f5eedf';
const YELLOW_LINE = '#e4d9b6';

/** Why a field is yellow, in words — shown under it so the owner knows what to check. */
function Why({ items }: { items: (string | false | null | undefined)[] }) {
  const list = items.filter(Boolean) as string[];
  if (!list.length) return null;
  return (
    <div style={{ marginTop: 6, display: 'grid', gap: 2 }}>
      {list.map(t => <div key={t} style={{ fontSize: 11.5, color: '#7a5a1f', lineHeight: 1.45 }}>⚠ {t}</div>)}
    </div>
  );
}

function mpnWhy(m: DraftMpn) {
  const y = (f: string) => m.yellow.includes(f);
  const conflict = m.current_board_qty != null && m.current_board_qty !== m.board_qty;
  return [
    y('mpn') && (m.match === 'near'
      ? `MPN: the sheet says “${m.text}”, the catalog has “${m.name}” — a close name, not identical. Check it is the same board, or pick another.`
      : m.match === 'dup'
        ? `MPN: “${m.text}” is written twice on this sheet. The second one is a different board — usually a made-up number such as ${m.text}-X for boards with other chips. Type its name below, or pick it if it already exists.`
      : m.match === 'new'
        ? `MPN: “${m.text}” is not in the catalog — confirming creates it as a new MPN. Pick an existing one if it is a spelling variant.`
        : m.inferred
          ? 'MPN: not written on the sheet — picked from the parts on its lines. Check the board type.'
          : 'MPN: the handwriting in the header was hard to read — check the board type.'),
    y('board_qty') && !conflict && !m.mixed && (m.inferred
      ? 'Boards: taken from the quantity on its line — check the number.'
      : m.board_qty == null
      ? 'Boards: no board count was read from the header — type it in.'
      : 'Boards: the board count was hard to read — check the number.'),
  ];
}

function lineWhy(l: DraftLine) {
  const y = (f: string) => l.yellow.includes(f);
  const read = l.raw_model ? `“${l.raw_model}”` : 'the handwriting';
  return [
    y('part') && (l.part_source === 'candidate'
      ? `Part: read as ${read}, changed to the known part ${l.part} (handwriting look-alikes such as G/6, B/8, S/5). Check it.`
      : l.part_source === 'near'
        ? `Part: read as ${read}; the closest known part is ${l.part}. Check it.`
        : l.part_source === 'board'
          ? `Part: read as ${read}; the closest part of this board type not yet on the sheet is ${l.part}. Check it.`
        : l.part_source === 'brand'
          ? `Part: read as ${read} — only the brand was clear; ${l.part} is ${l.brand}'s only known part here. Check it.`
        : l.part_source === 'unknown'
          ? `Part: ${read} is not a known part of this pallet's boards — check the spelling.`
          : `Part: ${read} was hard to read — check it.`),
    y('qty') && (l.qty == null ? 'Qty: no quantity was read — type it in.' : 'Qty: the number was hard to read — check it.'),
    y('index') && 'Sticker number (#) could not be read.',
    y('capacity') && 'Memory: this part has no memory class yet — pick 1G / 2G if it is memory.',
  ];
}
const RED = '#f3e2dd';
const RED_LINE = '#e4c4bb';

type MpnOption = { id: number; name: string };

export default function ChecklistScanReview({ scanId, onClose, onConfirmed, onChanged }: {
  scanId: number; onClose: () => void; onConfirmed: () => void;
  /** The pallet changed without closing the dialog (a confirm was undone). */
  onChanged?: () => void;
}) {
  const isMobile = useIsMobile();
  const toast = useToast();
  const [scan, setScan] = useState<ChecklistScan | null>(null);
  const [draft, setDraft] = useState<ScanDraft | null>(null);
  const [check, setCheck] = useState<ScanCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [viewer, setViewer] = useState(false);
  /** Undo asks first — in the dialog's title row, not a browser popup. */
  const [askUndo, setAskUndo] = useState(false);
  const [mpnOptions, setMpnOptions] = useState<MpnOption[]>([]);
  const [catalog, setCatalog] = useState<PartOption[]>([]);
  const previewTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const readOnly = scan?.status !== 'ready';

  useEffect(() => {
    let alive = true;
    scanApi.get(scanId).then(s => {
      if (!alive) return;
      setScan(s);
      const d = (s.status === 'confirmed' ? s.confirmed : null) ?? s.draft ?? null;
      setDraft(d);
      setCheck(d?.check ?? null);
    }).catch(e => setError(apiErrorMessage(e) || 'Could not load the scan.'));
    apiGet<{ chip_mpn: string; brand_name: string; slot_group: string }[]>('/chips/catalog/')
      .then(list => { if (alive) setCatalog(list.map(c => ({ part: c.chip_mpn, brand: c.brand_name, slot: c.slot_group }))); })
      .catch(() => {});
    apiGet<MpnOption[]>('/mpns/').then(list => { if (alive) setMpnOptions(list.map(m => ({ id: m.id, name: m.name }))); })
      .catch(() => {});
    return () => { alive = false; };
  }, [scanId]);

  /** A choice changed in the draft: keep it locally, refresh the reconciliation. */
  const choose = (mutate: (d: ScanDraft) => void) => {
    if (!draft || readOnly) return;
    const next: ScanDraft = JSON.parse(JSON.stringify(draft));
    mutate(next);
    setDraft(next);
    if (previewTimer.current) clearTimeout(previewTimer.current);
    previewTimer.current = setTimeout(() => {
      scanApi.preview(scanId, next).then(r => setCheck(r.check)).catch(() => {});
    }, 500);
  };

  /** A content edit: the server rebuilds the draft (no model call), keeping current ticks. */
  const rebuild = useCallback(async (body: { pallet_id?: number; overrides?: ScanOverrides }) => {
    if (!draft) return;
    setBusy(true);
    setError('');
    try {
      const s = await scanApi.rebuild(scanId, {
        ...body, previous: { mpns: draft.mpns, lines: draft.lines, delete_rows: draft.delete_rows },
      });
      setScan(s);
      setDraft(s.draft ?? null);
      setCheck(s.draft?.check ?? null);
    } catch (e) {
      setError(apiErrorMessage(e) || 'Could not update the draft.');
    } finally {
      setBusy(false);
    }
  }, [draft, scanId]);

  const confirm = async () => {
    if (!draft) return;
    setBusy(true);
    setError('');
    try {
      const s = await scanApi.confirm(scanId, draft);
      const r = s.result ?? {};
      // Plain words, only what happened (the toast picks its colour from the text: no "deleted").
      const did = [
        r.filled && `填入 ${r.filled} 行`, r.created && `新增 ${r.created} 行`, r.replaced && `覆盖 ${r.replaced} 行`,
        r.deleted && `清掉 ${r.deleted} 张空白标签`, r.pallet_mpns_created && `加入板型 ${r.pallet_mpns_created} 个`,
        r.pallet_mpns_updated && `更新板数 ${r.pallet_mpns_updated} 个`,
      ].filter(Boolean);
      toast(did.length ? `已保存：${did.join("，")}` : "已保存（没有变动）");
      onConfirmed();
    } catch (e) {
      setError(apiErrorMessage(e) || 'Confirm failed.');
    } finally {
      setBusy(false);
    }
  };

  const undo = async () => {
    setBusy(true);
    setError('');
    try {
      const s = await scanApi.undo(scanId);
      setScan(s);
      setDraft(s.draft ?? null);
      setCheck(s.draft?.check ?? null);
      toast('已撤销确认，可以修改后重新确认');
      onChanged?.();
    } catch (e) {
      setError(apiErrorMessage(e) || 'Undo failed.');
    } finally {
      setBusy(false);
      setAskUndo(false);
    }
  };

  const discard = async () => {
    setBusy(true);
    try { await scanApi.discard(scanId); toast('Discarded'); onClose(); }
    catch (e) { setError(apiErrorMessage(e) || 'Discard failed.'); }
    finally { setBusy(false); }
  };

  const blocking = !draft || !draft.pallet_id || draft.errors.length > 0;
  const title = (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
      {scan?.image_url && (
        <button onClick={() => setViewer(true)} title="放大照片 / Enlarge the photo" style={{
          display: 'block', padding: 0, width: 34, height: 42, border: '1px solid var(--hair-strong)', borderRadius: 3,
          background: 'var(--surface-2)', cursor: 'zoom-in', overflow: 'hidden', flexShrink: 0,
        }}>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={scan.image_url} alt="Checklist sheet" style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }} />
        </button>
      )}
      Checklist photo #{scanId}
      {scan && scan.status !== 'ready' && <Badge tone={scan.status === 'confirmed' ? 'ok' : 'neutral'}>{scan.status}</Badge>}
    </span>
  );

  const footer = readOnly ? (askUndo ? (
    <div style={{
      flex: 1, display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap',
      padding: '8px 12px', borderRadius: 8, background: '#fef2f2', border: '1px solid #fecaca',
    }}>
      <div style={{ flex: '1 1 320px', minWidth: 0, lineHeight: 1.5 }}>
        <div style={{ fontSize: 13.5, fontWeight: 700, color: 'var(--err)' }}>撤销这次确认？ · Undo this confirm?</div>
        <div style={{ fontSize: 12, color: 'var(--ink-2)' }}>
          这张照片写入的清单行、板型和板数会恢复成确认之前的样子，照片回到「待检查」，可以修改后重新确认。
        </div>
      </div>
      <Button variant="ghost" onClick={() => setAskUndo(false)} disabled={busy} style={{ height: 40 }}>取消 Cancel</Button>
      <Button variant="danger" onClick={undo} disabled={busy} style={{ height: 40, padding: '0 18px', borderColor: 'var(--err)', background: 'var(--err)', color: '#fff', fontWeight: 600 }}>
        {busy ? '处理中…' : '确认撤销'}
      </Button>
    </div>
  ) : (
    <>
      {scan?.status === 'confirmed' && (
        <Button variant="ghost" onClick={() => setAskUndo(true)} disabled={busy} style={{ height: 38, color: 'var(--err)' }}
          title="把这次确认写入的资料全部恢复，照片回到待检查">
          ↶ 撤销确认 · Undo confirm
        </Button>
      )}
      <Button variant="outline" onClick={onClose} style={{ height: 38 }}>Close</Button>
    </>
  )) : (
    <>
      <Button variant="ghost" onClick={discard} disabled={busy} style={{ height: 38, color: 'var(--ink-3)' }}>Discard</Button>
      <Button variant="outline" onClick={onClose} disabled={busy} style={{ height: 38 }}>Later</Button>
      <Button variant="primary" onClick={confirm} disabled={busy || blocking} style={{ height: 38, padding: '0 24px', fontWeight: 600 }}
        title={blocking ? 'Fix the red items first' : 'Write this to the pallet'}>
        {busy ? 'Working…' : 'Confirm'}
      </Button>
    </>
  );

  return (
    <Modal open onClose={onClose} width={1640} fill title={
      // The actions sit in the title row (no footer bar): more room for the review.
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', width: '100%' }}>
        {title}
        <div style={{ flex: askUndo ? '1 1 520px' : '1 1 auto', display: 'flex', alignItems: 'center', justifyContent: 'flex-end',
          gap: 8, flexWrap: 'wrap', fontSize: 14, fontWeight: 400 }}>
          {footer}
        </div>
      </div>}>
      {viewer && scan?.image_url && <PhotoViewer src={scan.image_url} onClose={() => setViewer(false)} />}
      {!draft ? (
        <div style={{ padding: 24, color: error ? 'var(--err)' : 'var(--ink-4)' }}>{error || 'Loading…'}</div>
      ) : (
        <div className="scan-review" style={{ display: 'flex', flexDirection: 'column', gap: 18, minWidth: 0, opacity: busy ? 0.6 : 1 }}>
          {error && <Banner tone="red">{error}</Banner>}
          {draft.errors.map((e, i) => <Banner key={`e${i}`} tone="red">{e}</Banner>)}
          {draft.warnings.map((w, i) => <Banner key={`w${i}`} tone="yellow">{w}</Banner>)}
          {check && <CheckSection check={check} />}

          <div style={{
            display: 'grid', gap: 18, alignItems: 'start',
            gridTemplateColumns: isMobile ? 'minmax(0,1fr)' : 'minmax(0,5fr) minmax(0,7fr)',
          }}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18, minWidth: 0 }}>
              <PalletSection draft={draft} readOnly={readOnly} onPick={id => rebuild({ pallet_id: id })} />
              <BoardsSection draft={draft} readOnly={readOnly} mpnOptions={mpnOptions} isMobile={isMobile}
                onChoose={choose} onOverride={o => rebuild({ overrides: o })} />
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18, minWidth: 0 }}>
              <LinesSection draft={draft} readOnly={readOnly} isMobile={isMobile} catalog={catalog}
                onChoose={choose} onOverride={o => rebuild({ overrides: o })} />
              <RowsSection draft={draft} readOnly={readOnly} onChoose={choose} />
            </div>
          </div>
          {draft.notes && <Banner tone="neutral">Reader&apos;s notes: {draft.notes}</Banner>}
        </div>
      )}
    </Modal>
  );
}

// ─────────────────────────────────────────────────────────── sections

function Section({ title, children, extra }: { title: string; children: React.ReactNode; extra?: React.ReactNode }) {
  return (
    <div style={{ border: '1px solid var(--hair)', borderRadius: 4, background: 'var(--surface)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', padding: '9px 16px', borderBottom: '1px solid var(--hair)', background: 'var(--surface-2)' }}>
        <span style={{ fontSize: 12.5, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--ink)', fontWeight: 700 }}>{title}</span>
        {extra}
      </div>
      <div style={{ padding: '14px 16px' }}>{children}</div>
    </div>
  );
}

function PalletSection({ draft, readOnly, onPick }: { draft: ScanDraft; readOnly: boolean; onPick: (id: number) => void }) {
  const l = draft.label;
  return (
    <Section title="Pallet" extra={
      <span style={{ fontSize: 11.5, color: 'var(--ink-3)' }}>
        Label: <b className="mono">{l.so_number || '—'}</b> · <b className="mono">{l.pallet_barcode || '—'}</b> ·{' '}
        <span style={l.weight_mismatch ? { background: YELLOW, padding: '1px 4px', borderRadius: 3 } : undefined}>
          {l.weight_text || '—'}{l.weight_mismatch && l.stored_weight != null ? ` (stored ${l.stored_weight} lb — not changed)` : ''}
        </span>
      </span>}>
      <select value={draft.pallet_id ?? ''} disabled={readOnly}
        onChange={e => e.target.value && onPick(Number(e.target.value))}
        style={{ ...fieldSty, width: '100%', background: !draft.pallet_id ? RED : l.pallet_near ? YELLOW : 'var(--surface)' }}>
        {!draft.pallet_id && <option value="">Pick the pallet…</option>}
        {draft.pallet_options.map(p => <option key={p.id} value={p.id}>{p.label} — {p.barcode}</option>)}
      </select>
    </Section>
  );
}

function BoardsSection({ draft, readOnly, mpnOptions, isMobile, onChoose, onOverride }: {
  draft: ScanDraft; readOnly: boolean; mpnOptions: MpnOption[]; isMobile: boolean;
  onChoose: (m: (d: ScanDraft) => void) => void; onOverride: (o: ScanOverrides) => void;
}) {
  return (
    <Section title={draft.switch ? '交换机组 / Network switch group' : 'Board types (MPN)'}
      extra={<span style={{ fontSize: 12, color: 'var(--ink-3)' }}>{draft.switch ? '每种芯片按片计价 · priced per piece' : 'from the header notes'}</span>}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        {draft.mpns.map((m, i) => (
          <MpnCard key={m.key} m={m} isSwitch={!!draft.switch} readOnly={readOnly} mpnOptions={mpnOptions} isMobile={isMobile}
            onChoose={fn => onChoose(d => fn(d.mpns[i]))} onOverride={o => onOverride({ mpns: { [m.key]: o } })} />
        ))}
        {draft.mpns.length === 0 && <div style={{ fontSize: 12.5, color: 'var(--ink-4)' }}>No board types were read from the header.</div>}
        {draft.missing_pallet_mpns.map(x => (
          <Banner key={x.mpn_id} tone="yellow">{x.name} ({x.board_qty ?? '—'} boards) is on this pallet but not on the sheet — kept as is.</Banner>
        ))}
      </div>
    </Section>
  );
}

function MpnCard({ m, isSwitch, readOnly, mpnOptions, isMobile, onChoose, onOverride }: {
  m: DraftMpn; isSwitch: boolean; readOnly: boolean; mpnOptions: MpnOption[]; isMobile: boolean;
  onChoose: (fn: (m: DraftMpn) => void) => void;
  onOverride: (o: NonNullable<ScanOverrides['mpns']>[string]) => void;
}) {
  const y = (f: string) => m.yellow.includes(f);
  const [newName, setNewName] = useState(m.new_name);
  const [qty, setQty] = useState(m.board_qty == null ? '' : String(m.board_qty));
  useEffect(() => { setNewName(m.new_name); setQty(m.board_qty == null ? '' : String(m.board_qty)); }, [m.new_name, m.board_qty]);
  const conflict = m.current_board_qty != null && m.current_board_qty !== m.board_qty;
  const options = [
    ...m.suggestions.map(s => ({ id: s.id, name: s.name })),
    ...mpnOptions.filter(o => !m.suggestions.some(s => s.id === o.id) && o.id === m.mpn_id),
    ...mpnOptions.filter(o => !m.suggestions.some(s => s.id === o.id) && o.id !== m.mpn_id),
  ];
  const additions = m.chips.filter(c => !c.exists);
  const existing = m.chips.filter(c => c.exists);
  return (
    <div style={{ border: `1px solid ${y('mpn') || y('board_qty') ? YELLOW_LINE : 'var(--hair)'}`, borderRadius: 4, padding: 14, opacity: m.skip ? 0.55 : 1 }}>
      <div style={{ display: 'grid', gridTemplateColumns: isMobile ? '1fr' : 'minmax(0,1fr) 96px', gap: 8, alignItems: 'end' }}>
        <label style={{ display: 'block', minWidth: 0 }}>
          <span style={miniLabel}>{isSwitch
            ? <>交换机组 · 每种芯片按片计价（不计板数）</>
            : m.inferred
            ? <>纸上没写 · 从型号推断{m.mixed ? '（杂项板，不计板数）' : '（板数 = 这几行的数量）'}</>
            : <>Sheet: <b className="mono" style={{ color: 'var(--ink)' }}>{m.text || '—'}</b></>}
            {m.match === 'near' && ' · close match, check it'}{m.match === 'new' && ' · not found — new MPN'}{m.match === 'dup' && ' · written twice — name this board'}</span>
          <select disabled={readOnly} value={m.mpn_id ?? 'new'}
            onChange={e => e.target.value === 'new' ? onOverride({ mpn_id: null, new_name: newName || m.text })
              : onOverride({ mpn_id: Number(e.target.value) })}
            style={{ ...fieldSty, width: '100%', background: m.match === 'dup' ? RED : y('mpn') ? YELLOW : 'var(--surface)' }}>
            {options.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}
            <option value="new">➕ New MPN…</option>
          </select>
        </label>
        <label style={{ display: 'block' }}>
          <span style={miniLabel}>Boards</span>
          <input inputMode="numeric" value={m.mixed ? '' : qty} disabled={readOnly || m.mixed}
            placeholder={m.mixed ? '不计' : undefined}
            title={m.mixed ? '杂项板不计板数 · A mixed-device board has no board count' : undefined}
            onChange={e => setQty(e.target.value.replace(/[^\d]/g, ''))}
            onBlur={() => { const n = qty === '' ? null : Number(qty); if (n !== m.board_qty) onOverride({ board_qty: n }); }}
            style={{ ...fieldSty, width: '100%', background: m.mixed ? 'var(--surface-2, #f1efea)' : y('board_qty') ? YELLOW : 'var(--surface)',
                     cursor: m.mixed ? 'not-allowed' : undefined }} />
        </label>
      </div>
      {m.mpn_id == null && (
        <label style={{ display: 'block', marginTop: 8 }}>
          <span style={miniLabel}>New MPN name</span>
          <input value={newName} disabled={readOnly} onChange={e => setNewName(e.target.value)}
            onBlur={() => newName.trim() && newName !== m.new_name && onOverride({ mpn_id: null, new_name: newName.trim() })}
            style={{ ...fieldSty, width: '100%', background: m.match === 'dup' ? RED : YELLOW }} />
        </label>
      )}
      <Why items={mpnWhy(m)} />
      {conflict && (
        <div style={{ marginTop: 8, padding: 8, background: YELLOW, borderRadius: 3, fontSize: 12.5 }}>
          This pallet already has <b>{m.current_board_qty}</b> boards of it; the sheet says <b>{m.board_qty ?? '—'}</b>.
          <div style={{ display: 'flex', gap: 14, marginTop: 6, flexWrap: 'wrap' }}>
            <Radio checked={m.board_qty_choice === 'sheet'} disabled={readOnly} onChange={() => onChoose(x => { x.board_qty_choice = 'sheet'; })}>Use sheet ({m.board_qty ?? '—'})</Radio>
            <Radio checked={m.board_qty_choice === 'keep'} disabled={readOnly} onChange={() => onChoose(x => { x.board_qty_choice = 'keep'; })}>Keep {m.current_board_qty}</Radio>
          </div>
        </div>
      )}
      <div style={{ marginTop: 10, fontSize: 12, color: 'var(--ink-3)' }}>
        <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-2)', marginRight: 4 }}>Chips:</span>{existing.map(c => (
          <span key={c.part} className="mono" style={chipTag} title={c.note || undefined}>
            {c.part}{c.slot_group ? ` · ${c.slot_group}` : ''}{c.note ? ' ⚠' : ''}
          </span>
        ))}
        {existing.length === 0 && additions.length === 0 && <span>none listed</span>}
      </div>
      {additions.map(c => (
        <label key={c.part} style={{ display: 'flex', alignItems: 'flex-start', gap: 8, marginTop: 6, padding: '6px 8px', minHeight: 40,
          background: c.shared ? YELLOW : 'var(--surface-2)', borderRadius: 3, fontSize: 12.5, cursor: readOnly ? 'default' : 'pointer' }}>
          <input type="checkbox" checked={c.apply} disabled={readOnly} style={checkSty}
            onChange={e => onChoose(x => { const t = x.chips.find(k => k.part === c.part); if (t) t.apply = e.target.checked; })} />
          <span>
            Add <b className="mono">{c.part}</b>{c.brand ? ` (${c.brand})` : ''}{c.slot_group ? `, slot ${c.slot_group}` : ''} to MPN <b>{m.name || m.text}</b>
            {c.variable_qty && <span style={{ color: 'var(--ink-3)' }}> · 不计数量 (variable qty)</span>}
            {c.shared && <span style={{ color: '#a87a2b' }}> — affects all orders using this MPN</span>}
            {isSwitch && c.chip_cost != null && <span style={{ color: 'var(--ink-3)' }}> · ${Number(c.chip_cost).toFixed(3)} / pc</span>}
            {isSwitch && c.chip_cost == null && (
              <span style={{ background: YELLOW, color: '#8a5a00', padding: '0 4px', borderRadius: 2, marginLeft: 4 }}>
                没有单价 · {c.note || 'no price yet'}
              </span>
            )}
          </span>
        </label>
      ))}
      {m.unresolved.map(u => (
        <div key={u.text} style={{ marginTop: 6, padding: 8, background: YELLOW, borderRadius: 3, fontSize: 12.5 }}>
          Couldn&apos;t tell which part <b className="mono">{u.text}</b> means.{' '}
          <select disabled={readOnly} defaultValue="" style={{ ...fieldSty, height: 36 }}
            onChange={e => e.target.value && onOverride({ items: { [u.text]: e.target.value } })}>
            <option value="">Pick…</option>
            {u.options.map(o => <option key={o} value={o}>{o}</option>)}
          </select>
        </div>
      ))}
      {m.notes.map((n, i) => <div key={i} style={{ fontSize: 11.5, color: 'var(--ink-4)', marginTop: 4 }}>{n}</div>)}
    </div>
  );
}

const ACTION_TEXT: Record<DraftLine['action'], string> = {
  fill: '填入空白标签', same: '已存过，不变', conflict: '和系统里的不同', create: '新增一行', flag: '不会存入',
};
/** Hover text: what Confirm does with the line. */
const ACTION_HINT: Record<DraftLine['action'], string> = {
  fill: 'This sticker was printed but empty in the system — Confirm writes this part and qty into it.',
  same: 'The system already has exactly this on the sticker — nothing changes.',
  conflict: 'The system already has something different on this sticker — choose which one to keep below.',
  create: 'No such sticker in the system yet — Confirm adds it as a new line.',
  flag: 'This line cannot be saved as it is — see the red note.',
};
const ACTION_TAG: Record<DraftLine['action'], React.CSSProperties> = {
  fill: {},
  same: { background: 'var(--surface-2)', color: 'var(--ink-3)', border: '1px solid var(--hair)' },
  create: { background: '#e6f2ea', color: '#2f6b45', border: '1px solid #bcdcc7' },
  conflict: { background: '#f5eedf', color: '#8a6420', border: '1px solid #e4d9b6' },
  flag: { background: '#f3e2dd', color: 'var(--err)', border: '1px solid #e4c4bb' },
};
const CAPACITY_SOURCE: Record<string, string> = {
  catalog: '型号库', dictionary: '对照表', decoded: '从型号推算', owner: '手动选择',
};

interface PartOption { part: string; brand: string; slot: string }

const partKey = (s: string) => s.toUpperCase().replace(/[^0-9A-Z]/g, '');

/** Part number: type it, or open the list and pick. The list shows everything when opened
 *  (the misread text is not used as a filter); typing filters it. */
function PartPicker({ value, disabled, yellow, groups, onChange, onCommit }: {
  value: string; disabled: boolean; yellow: boolean;
  groups: { title: string; items: PartOption[] }[];
  onChange: (v: string) => void; onCommit: (v: string) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');          // '' = show all
  const [pos, setPos] = useState<{ left: number; top: number; width: number; up: boolean } | null>(null);
  const [active, setActive] = useState(0);
  const picked = useRef(false);     // a pick already committed: the blur that follows must not

  const place = () => {
    const r = inputRef.current?.getBoundingClientRect();
    if (!r) return;
    const up = window.innerHeight - r.bottom < 280 && r.top > window.innerHeight - r.bottom;
    setPos({ left: r.left, top: up ? r.top : r.bottom, width: Math.max(r.width, 300), up });
  };
  const show = () => { if (disabled) return; place(); setQuery(''); setActive(0); setOpen(true); };
  useEffect(() => {
    if (!open) return;
    const close = (e: Event) => { if (!(e.target as HTMLElement)?.closest?.('.part-picker-list')) setOpen(false); };
    window.addEventListener('scroll', close, true);
    window.addEventListener('resize', close);
    return () => { window.removeEventListener('scroll', close, true); window.removeEventListener('resize', close); };
  }, [open]);

  const q = partKey(query);
  const seen = new Set<string>();
  const shown = groups.map(g => ({
    title: g.title,
    items: g.items.filter(o => {
      const k = partKey(o.part);
      if (!k || seen.has(k) || (q && !k.includes(q))) return false;
      seen.add(k);
      return true;
    }).slice(0, 200),
  })).filter(g => g.items.length);
  const flat = shown.flatMap(g => g.items);

  const pick = (o: PartOption) => {
    picked.current = true;
    onChange(o.part); onCommit(o.part); setOpen(false); inputRef.current?.blur();
  };

  return (
    <div style={{ position: 'relative', display: 'flex' }}>
      <input ref={inputRef} value={value} disabled={disabled}
        onChange={e => { onChange(e.target.value); setQuery(e.target.value); setActive(0); if (!open) { place(); setOpen(true); } }}
        onFocus={e => e.target.select()}
        onClick={() => { if (!open) show(); }}
        onBlur={() => { setOpen(false); if (picked.current) picked.current = false; else onCommit(value); }}
        onKeyDown={e => {
          if (e.key === 'ArrowDown') { e.preventDefault(); if (!open) show(); else setActive(a => Math.min(a + 1, flat.length - 1)); }
          else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(a => Math.max(a - 1, 0)); }
          else if (e.key === 'Enter') { if (open && query && flat[active]) pick(flat[active]); else (e.target as HTMLInputElement).blur(); }
          else if (e.key === 'Escape') setOpen(false);
        }}
        className="mono" style={{ ...fieldSty, width: '100%', paddingRight: 30, background: yellow ? YELLOW : 'var(--surface)' }} />
      <button type="button" tabIndex={-1} disabled={disabled} title="从现有型号选择 / Pick an existing part"
        onMouseDown={e => { e.preventDefault(); if (open) setOpen(false); else { inputRef.current?.focus(); show(); } }}
        style={{ position: 'absolute', right: 1, top: 1, bottom: 1, width: 28, border: 0, borderLeft: '1px solid var(--hair)',
          background: 'transparent', cursor: disabled ? 'default' : 'pointer', color: 'var(--ink-3)', fontSize: 11 }}>▼</button>
      {open && pos && createPortal(
        <div className="part-picker-list" onMouseDown={e => e.preventDefault()} style={{
          position: 'fixed', left: pos.left, width: pos.width, zIndex: 1600, maxHeight: 280, overflowY: 'auto',
          ...(pos.up ? { bottom: window.innerHeight - pos.top + 2 } : { top: pos.top + 2 }),
          background: 'var(--surface)', border: '1px solid var(--hair-strong)', borderRadius: 6,
          boxShadow: '0 8px 24px rgba(0,0,0,.14)', fontSize: 13,
        }}>
          {shown.length === 0 && <div style={{ padding: '8px 10px', color: 'var(--ink-4)' }}>没有符合的型号 — 直接输入新的型号即可</div>}
          {shown.map(g => (
            <div key={g.title}>
              <div style={{ padding: '6px 10px 3px', fontSize: 10.5, color: 'var(--ink-4)', textTransform: 'uppercase',
                letterSpacing: '0.05em', background: 'var(--surface-2)', position: 'sticky', top: 0 }}>{g.title}</div>
              {g.items.map(o => {
                const i = flat.indexOf(o);
                return (
                  <div key={o.part} onClick={() => pick(o)} onMouseEnter={() => setActive(i)} style={{
                    padding: '5px 10px', cursor: 'pointer', display: 'flex', gap: 8, alignItems: 'baseline',
                    background: i === active && query ? 'var(--surface-2)' : undefined,
                  }}>
                    <span className="mono" style={{ fontWeight: 600 }}>{o.part}</span>
                    <span style={{ fontSize: 11.5, color: 'var(--ink-4)' }}>{[o.brand, o.slot].filter(Boolean).join(' · ')}</span>
                  </div>
                );
              })}
            </div>
          ))}
        </div>, document.body)}
    </div>
  );
}

function LinesSection({ draft, readOnly, isMobile, catalog, onChoose, onOverride }: {
  draft: ScanDraft; readOnly: boolean; isMobile: boolean; catalog: PartOption[];
  onChoose: (m: (d: ScanDraft) => void) => void; onOverride: (o: ScanOverrides) => void;
}) {
  // Parts of this sheet's board types first: the line is almost always one of them.
  const onBoards: PartOption[] = [];
  for (const m of draft.mpns) for (const c of m.chips) {
    if (c.part && !onBoards.some(o => o.part === c.part)) onBoards.push({ part: c.part, brand: c.brand, slot: c.slot_group });
  }
  const counts = draft.lines.reduce<Record<string, number>>((a, l) => ({ ...a, [l.action]: (a[l.action] ?? 0) + 1 }), {});
  return (
    <Section title="Checklist lines" extra={
      <span style={{ fontSize: 11.5, color: 'var(--ink-4)' }}>
        {Object.entries(counts).map(([k, n]) => `${n} ${ACTION_TEXT[k as DraftLine['action']]}`).join(' · ')}
      </span>}>
      <div style={{ display: 'flex', flexDirection: 'column' }}>
        {!isMobile && draft.lines.length > 0 && (
          <div style={{ ...LINE_GRID, fontSize: 12, fontWeight: 700, color: 'var(--ink-2)', textTransform: 'uppercase', letterSpacing: '0.05em', padding: '0 8px 8px', borderBottom: '1px solid var(--hair-strong)' }}>
            <span>#</span><span>Part</span><span style={{ textAlign: 'right' }}>Qty</span><span>Memory</span>
          </div>
        )}
        {draft.lines.map((l, i) => (
          <LineRow key={`${l.index}-${i}`} l={l} readOnly={readOnly} isMobile={isMobile} classes={draft.capacity_classes}
            onBoards={onBoards} catalog={catalog}
            onChoose={fn => onChoose(d => fn(d.lines[i]))}
            onOverride={onOverride} />
        ))}
        {draft.lines.length === 0 && <div style={{ fontSize: 12.5, color: 'var(--ink-4)' }}>No lines were read.</div>}
      </div>
    </Section>
  );
}

function LineRow({ l, readOnly, isMobile, classes, onBoards, catalog, onChoose, onOverride }: {
  l: DraftLine; readOnly: boolean; isMobile: boolean; classes: string[]; onBoards: PartOption[]; catalog: PartOption[];
  onChoose: (fn: (l: DraftLine) => void) => void; onOverride: (o: ScanOverrides) => void;
}) {
  const [part, setPart] = useState(l.part);
  const [qty, setQty] = useState(l.qty == null ? '' : String(l.qty));
  useEffect(() => { setPart(l.part); setQty(l.qty == null ? '' : String(l.qty)); }, [l.part, l.qty]);
  const y = (f: string) => l.yellow.includes(f);
  const key = String(l.index);
  const red = l.action === 'flag';
  const capChoices = Array.from(new Set([...(l.capacity_options.length ? l.capacity_options : classes), ...(l.capacity ? [l.capacity] : []), '1G', '2G']));
  const commitPart = (v: string = part) => { if (v.trim() !== l.part) onOverride({ lines: { [key]: { part: v.trim() } } }); };
  const commitQty = () => { const n = qty === '' ? null : Number(qty); if (n !== l.qty) onOverride({ lines: { [key]: { qty: n } } }); };
  const editable = !readOnly && l.index != null;
  return (
    <div style={{
      borderTop: `1px solid ${red ? RED_LINE : l.action === 'conflict' ? YELLOW_LINE : 'var(--hair)'}`,
      background: red ? RED : 'transparent', padding: isMobile ? '10px 4px' : '10px 8px',
    }}>
      <div style={isMobile ? { display: 'grid', gap: 8, alignItems: 'end', gridTemplateColumns: '40px minmax(0,1fr) 84px' } : LINE_GRID}>
        <div>
          {isMobile && <span style={miniLabel}>#</span>}
          <div className="mono" style={{ fontSize: 13.5, fontWeight: 600, background: y('index') ? YELLOW : undefined }}>{l.index ?? '?'}</div>
          {l.ng && <div style={{ display: 'inline-block', marginTop: 3, padding: '0 5px', borderRadius: 3, fontSize: 10.5, fontWeight: 700,
            color: '#fff', background: 'var(--err)' }}>NG</div>}
        </div>
        <label style={{ minWidth: 0 }}>
          {isMobile && <span style={miniLabel}>{l.brand ? `${l.brand} · ` : ''}part</span>}
          <PartPicker value={part} disabled={!editable || !!l.ng} yellow={y('part')}
            groups={[
              { title: '这个栈板的板型 · On this pallet\'s boards', items: onBoards },
              { title: '系统猜的 · Suggested', items: l.candidates.map(c => catalog.find(o => o.part === c) ?? { part: c, brand: '', slot: '' }) },
              { title: '全部型号 · All parts', items: catalog },
            ]}
            onChange={v => setPart(v.toUpperCase())}
            onCommit={v => commitPart(v)} />
        </label>
        <label>
          {isMobile && <span style={miniLabel}>Qty</span>}
          <input inputMode="numeric" value={qty} disabled={!editable} onChange={e => setQty(e.target.value.replace(/[^\d]/g, ''))}
            onBlur={commitQty} onKeyDown={e => e.key === 'Enter' && (e.target as HTMLInputElement).blur()}
            style={{ ...fieldSty, width: '100%', textAlign: 'right', background: y('qty') ? YELLOW : 'var(--surface)' }} />
        </label>
        <label style={isMobile ? { gridColumn: '1 / span 2' } : undefined}>
          {isMobile && <span style={miniLabel}>Memory</span>}
          <select value={l.capacity ?? ''} disabled={!editable || !l.part}
            title={l.capacity && l.capacity_source ? `${l.capacity} 来自${CAPACITY_SOURCE[l.capacity_source] ?? l.capacity_source}` : undefined}
            onChange={e => onOverride({ capacity: { [l.part]: e.target.value } })}
            style={{ ...fieldSty, width: '100%', background: y('capacity') ? YELLOW : 'var(--surface)' }}>
            <option value="">—</option>
            {capChoices.map(c => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
      </div>
      {/* "Fill an empty label" is the normal case (counted in the section title); only the
          others get a tag, so the lines that need a look stand out. */}
      {l.ng && (
        <div style={{ marginTop: 6, paddingLeft: isMobile ? 0 : 48, fontSize: 12, color: 'var(--err)', fontWeight: 600 }}>
          #{l.ng_of} 的不良品（纸上写「不良 {l.qty ?? '?'}」）· 型号跟着 #{l.ng_of}，确认后新增一行 NG，记得补印 #{l.index} 的标签
        </div>
      )}
      {l.action !== 'fill' && !l.ng && (
        <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginTop: 6, paddingLeft: isMobile ? 0 : 48, fontSize: 12 }}>
          <span style={{ ...ACTION_TAG[l.action], padding: '1px 8px', borderRadius: 10, fontWeight: 700, whiteSpace: 'nowrap' }}>
            {ACTION_TEXT[l.action]}
          </span>
          <span style={{ color: 'var(--ink-3)' }}>{ACTION_HINT[l.action]}</span>
        </div>
      )}
      {!y('part') && l.raw_model && l.raw_model !== l.part && (
        <div style={{ fontSize: 11, color: 'var(--ink-4)', marginTop: 3, paddingLeft: isMobile ? 0 : 44 }}>read “{l.raw_model}”{l.brand ? ` · ${l.brand}` : ''}</div>
      )}
      <div style={{ paddingLeft: isMobile ? 0 : 44 }}><Why items={lineWhy(l)} /></div>
      {l.flag && <div style={{ fontSize: 12, color: 'var(--err)', marginTop: 6 }}>{l.flag}</div>}
      {l.action === 'conflict' && l.existing && (
        <div style={{ marginTop: 8, padding: 8, background: YELLOW, borderRadius: 3, fontSize: 12.5 }}>
          The system already has <b className="mono">{[l.existing.brand, l.existing.model].filter(Boolean).join(' ') || '—'}</b> × <b>{l.existing.qty ?? '—'}</b> on #{l.index}.
          <div style={{ display: 'flex', gap: 14, marginTop: 6, flexWrap: 'wrap' }}>
            <Radio checked={!l.use_sheet} disabled={readOnly} onChange={() => onChoose(x => { x.use_sheet = false; })}>Keep the system&apos;s</Radio>
            <Radio checked={l.use_sheet} disabled={readOnly} onChange={() => onChoose(x => { x.use_sheet = true; })}>Use the sheet&apos;s</Radio>
          </div>
        </div>
      )}
    </div>
  );
}

function RowsSection({ draft, readOnly, onChoose }: {
  draft: ScanDraft; readOnly: boolean; onChoose: (m: (d: ScanDraft) => void) => void;
}) {
  if (!draft.delete_rows.length && !draft.extra_rows.length) return null;
  return (
    <Section title="Rows not on the sheet">
      {draft.delete_rows.map((r, i) => (
        <label key={r.row_id} style={{ display: 'flex', alignItems: 'center', gap: 8, minHeight: 40, fontSize: 12.5, cursor: 'pointer' }}>
          <input type="checkbox" checked={r.apply} disabled={readOnly} style={checkSty}
            onChange={e => onChoose(d => { d.delete_rows[i].apply = e.target.checked; })} />
          Delete empty label <b className="mono">#{r.index}</b> <span style={{ color: 'var(--ink-4)' }}>(printed but not used)</span>
        </label>
      ))}
      {draft.extra_rows.map(r => (
        <div key={r.row_id} style={{ fontSize: 12.5, padding: '6px 0', color: '#a87a2b' }}>
          #{r.index ?? '?'} {r.model ? <span className="mono">{r.model} × {r.qty ?? '—'}</span> : ''} — {r.reason}; left as it is.
        </div>
      ))}
    </Section>
  );
}

/** 数量核对: boards × chips per board vs the chips on the lines, one chip per slot. */
function CheckSection({ check }: { check: ScanCheck }) {
  const head = {
    ok: { fg: 'var(--accent-2)', text: '✓ 全部对上 · Adds up' },
    mismatch: { fg: '#a8402b', text: '✕ 有数量对不上 · Doesn’t add up (you may still confirm)' },
    incomplete: { fg: '#7a5a1f', text: '部分行还没有零件或数量 · Some lines are incomplete' },
    none: { fg: 'var(--ink-4)', text: '还没有可核对的 · Nothing to check yet' },
    error: { fg: '#a8402b', text: check.error || 'This draft cannot be applied as it is.' },
  }[check.status];
  const slots = check.slots.filter(s => s.status !== 'absent');
  const bad = check.status === 'mismatch' || check.status === 'error';
  return (
    <div style={{
      display: 'flex', alignItems: 'center', gap: '6px 10px', flexWrap: 'wrap', padding: '7px 10px', borderRadius: 4,
      border: `1px solid ${bad ? RED_LINE : 'var(--hair)'}`, background: bad ? RED : 'var(--surface-2)',
    }} title="板数 × 每块板的芯片数，应等于清单上的数量 · Boards × chips per board = chips on the lines">
      <span style={{ fontSize: 12.5, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--ink)', fontWeight: 700 }}>
        数量核对 · Count check
      </span>
      <span style={{ fontSize: 12, fontWeight: 600, color: head.fg }}>{head.text}</span>
      {slots.map(s => {
        const ok = s.status === 'ok';
        return (
          <span key={s.label} title={s.parts.length > 1 ? s.parts.map(p => `${p.chip_mpn} ${p.qty}`).join(' + ') : undefined}
            style={{
              display: 'inline-flex', alignItems: 'center', gap: 5, padding: '2px 8px', borderRadius: 3, fontSize: 12,
              border: `1px solid ${ok ? 'var(--hair)' : RED_LINE}`, background: ok ? 'var(--surface)' : '#fff',
            }}>
            <b className="mono" style={{ fontWeight: 600 }}>{s.label}</b>
            <span className="num" style={{ color: 'var(--ink-3)' }}>板 {s.expected} · 单 {s.actual}</span>
            <b style={{ color: ok ? 'var(--accent-2)' : 'var(--err)' }}>{ok ? '✓' : (s.diff > 0 ? `+${s.diff}` : s.diff)}</b>
          </span>
        );
      })}
      {check.unmatched.map((u, i) => (
        <div key={`u${i}`} style={{ flexBasis: '100%', fontSize: 12, color: '#a8402b' }}>
          <b className="mono">{u.model}</b> × {u.qty} — on no board of this pallet (fix the part, or pick the right board type)
        </div>
      ))}
    </div>
  );
}

// ─────────────────────────────────────────────────────────── bits

function Banner({ tone, children }: { tone: 'red' | 'yellow' | 'neutral'; children: React.ReactNode }) {
  const c = tone === 'red' ? { bg: RED, b: RED_LINE, fg: '#a8402b' } : tone === 'yellow' ? { bg: YELLOW, b: YELLOW_LINE, fg: '#7a5a1f' }
    : { bg: 'var(--surface-2)', b: 'var(--hair)', fg: 'var(--ink-3)' };
  return <div style={{ padding: '8px 12px', background: c.bg, border: `1px solid ${c.b}`, borderRadius: 4, color: c.fg, fontSize: 12.5 }}>{children}</div>;
}

function Radio({ checked, disabled, onChange, children }: { checked: boolean; disabled?: boolean; onChange: () => void; children: React.ReactNode }) {
  return (
    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, minHeight: 36, cursor: disabled ? 'default' : 'pointer' }}>
      <input type="radio" checked={checked} disabled={disabled} onChange={onChange} style={checkSty} />
      {children}
    </label>
  );
}

// 16px text keeps iOS Safari from zooming the page when a field is focused.
const fieldSty: React.CSSProperties = {
  height: 40, padding: '0 10px', border: '1px solid var(--hair-strong)', borderRadius: 3,
  fontSize: 16, fontFamily: 'inherit', color: 'var(--ink)', boxSizing: 'border-box', outline: 'none',
};
const miniLabel: React.CSSProperties = { display: 'block', fontSize: 12.5, fontWeight: 600, color: 'var(--ink-2)', marginBottom: 5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' };
const checkSty: React.CSSProperties = { width: 20, height: 20, flexShrink: 0, margin: 0 };
const chipTag: React.CSSProperties = { display: 'inline-block', padding: '1px 6px', margin: '2px 4px 2px 0', border: '1px solid var(--hair)', borderRadius: 3, background: 'var(--surface-2)', fontSize: 11.5 };
const LINE_GRID: React.CSSProperties = {
  display: 'grid', gap: 12, alignItems: 'center', gridTemplateColumns: '36px minmax(0,1fr) 96px 96px',
};

/** Full-screen photo: fit to screen, or 1.5× / 2× / 3× to compare the handwriting; drag-scroll, rotate. */
function PhotoViewer({ src, onClose }: { src: string; onClose: () => void }) {
  const [scale, setScale] = useState(0);         // 0 = fit the screen
  const [rot, setRot] = useState(0);
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); onClose(); } };
    window.addEventListener('keydown', k, true);
    return () => window.removeEventListener('keydown', k, true);
  }, [onClose]);
  const btn = (on: boolean): React.CSSProperties => ({
    height: 34, minWidth: 44, padding: '0 10px', borderRadius: 4, cursor: 'pointer', fontSize: 13, fontFamily: 'inherit',
    border: '1px solid rgba(255,255,255,0.25)', background: on ? '#fff' : 'transparent', color: on ? '#1a1917' : '#fff',
  });
  return createPortal(
    <div onClick={e => e.stopPropagation()} style={{
      position: 'fixed', inset: 0, zIndex: 1500, background: 'rgba(16,16,15,0.94)', display: 'flex', flexDirection: 'column',
    }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '10px 12px', flexWrap: 'wrap' }}>
        {([[0, '适合 Fit'], [1.5, '1.5×'], [2, '2×'], [3, '3×']] as const).map(([v, t]) => (
          <button key={v} style={btn(scale === v)} onClick={() => setScale(v)}>{t}</button>
        ))}
        <button style={btn(false)} onClick={() => setRot(r => (r + 90) % 360)} title="Rotate">↻ 旋转</button>
        <button style={{ ...btn(false), marginLeft: 'auto' }} onClick={onClose}>✕ 关闭 Close</button>
      </div>
      <div onClick={e => { if (e.target === e.currentTarget) onClose(); }}
        style={{ flex: 1, overflow: 'auto', display: 'flex', padding: 12 }}>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={src} alt="Checklist sheet" onClick={() => setScale(v => (v === 0 ? 2 : 0))}
          style={{
            margin: 'auto', display: 'block', transform: rot ? `rotate(${rot}deg)` : undefined,
            cursor: scale === 0 ? 'zoom-in' : 'zoom-out',
            ...(scale === 0
              ? { maxWidth: '100%', maxHeight: '100%', objectFit: 'contain' as const }
              : { width: `${scale * 100}%`, maxWidth: 'none' }),
          }} />
      </div>
    </div>,
    document.body,
  );
}
