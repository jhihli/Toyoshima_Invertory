'use client';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { Button, Empty, useToast, thS, tdS } from '@/app/ui/components';
import { apiErrorMessage } from '@/app/lib/api';
import { bidApi, type Bid } from '@/app/lib/bidApi';
import { ReadingLine, useTick } from '@/app/ui/pallet/ScanProgress';
import { BidStatusBadge, CameraIcon, PlusIcon, fmt, panel } from './parts';

/** Bid list + the screenshot drop zone (pick a file, drop one, or paste with Ctrl+V). */
export default function BidsTab() {
  const router = useRouter();
  const toastFn = useToast();
  const toastRef = useRef(toastFn);
  toastRef.current = toastFn;
  const toast = useCallback((m: string) => toastRef.current(m), []);
  const [items, setItems] = useState<Bid[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [drag, setDrag] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    try { setItems(await bidApi.list()); } catch { toast('Failed to load bids'); setItems([]); }
  }, [toast]);
  useEffect(() => { load(); }, [load]);

  const reading = (items || []).some(b => b.status === 'processing' && !b.is_stale);
  useTick(reading);
  useEffect(() => {
    if (!reading) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [reading, load]);

  const upload = useCallback(async (file: File | null | undefined) => {
    if (!file || busy) return;
    if (!file.type.startsWith('image/')) { toast('That is not an image — use a PNG or JPEG screenshot'); return; }
    setBusy(true);
    try {
      const b = await bidApi.upload(file);
      toast('Screenshot uploaded — reading it on the office GPU');
      setItems(xs => [b, ...(xs || [])]);
    } catch (e) { toast(apiErrorMessage(e) || 'Upload failed'); }
    finally { setBusy(false); if (fileRef.current) fileRef.current.value = ''; }
  }, [busy, toast]);

  // Ctrl+V a screenshot straight from the clipboard (Win+Shift+S → paste).
  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const f = Array.from(e.clipboardData?.files || []).find(x => x.type.startsWith('image/'));
      if (f) { e.preventDefault(); upload(f); }
    };
    window.addEventListener('paste', onPaste);
    return () => window.removeEventListener('paste', onPaste);
  }, [upload]);

  const manual = async () => {
    try {
      const b = await bidApi.createManual();
      router.push(`/bids/${b.id}`);
    } catch (e) { toast(apiErrorMessage(e) || 'Could not create the bid'); }
  };

  return (
    <>
      <div
        onDragOver={e => { e.preventDefault(); setDrag(true); }}
        onDragLeave={() => setDrag(false)}
        onDrop={e => { e.preventDefault(); setDrag(false); upload(e.dataTransfer.files?.[0]); }}
        style={{
          ...panel, borderStyle: 'dashed', borderColor: drag ? 'var(--accent)' : 'var(--hair-strong)',
          background: drag ? 'var(--accent-light)' : 'var(--surface)',
          padding: '16px 18px', display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 12,
          transition: 'background .12s, border-color .12s',
        }}>
        <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp" hidden
          onChange={e => upload(e.target.files?.[0])} />
        <Button variant="primary" icon={<CameraIcon />} disabled={busy} onClick={() => fileRef.current?.click()}>
          {busy ? 'Uploading…' : '上传 Bid 截图 / Upload screenshot'}
        </Button>
        <div style={{ fontSize: 12, color: 'var(--ink-3)', flex: '1 1 260px', lineHeight: 1.5 }}>
          Screenshot the buyer&apos;s table (MPN … Line Number, Quantity), then pick it, drop it here, or press <b>Ctrl+V</b>.
          Nothing leaves stock until you review and confirm.
        </div>
        <Button variant="ghost" icon={<PlusIcon />} onClick={manual}>New by hand</Button>
      </div>

      <div style={{ ...panel, marginTop: 16 }}>
        <div className="table-scroll">
          <table style={{ width: '100%', borderCollapse: 'collapse', minWidth: 760 }}>
            <thead>
              <tr>
                <th style={thS}>Bid</th>
                <th style={thS}>Date</th>
                <th style={thS}>Status</th>
                <th style={{ ...thS, textAlign: 'right' }}>Lines</th>
                <th style={{ ...thS, textAlign: 'right' }}>Chips</th>
                <th style={thS}>Buyer / PO</th>
                <th style={thS}>Picked up</th>
              </tr>
            </thead>
            <tbody>
              {items == null && <tr><td colSpan={7}><Empty label="Loading…" /></td></tr>}
              {items?.length === 0 && (
                <tr><td colSpan={7}><Empty label="No bids yet" sub="Upload a screenshot of the buyer's bid table to start." /></td></tr>
              )}
              {items?.map(b => (
                <tr key={b.id} onClick={() => router.push(`/bids/${b.id}`)}
                  style={{ borderBottom: '1px solid var(--hair)', cursor: 'pointer' }}
                  onMouseEnter={e => (e.currentTarget.style.background = 'var(--surface-2)')}
                  onMouseLeave={e => (e.currentTarget.style.background = 'transparent')}>
                  <td style={{ ...tdS, fontSize: 13 }}>
                    {b.name || `Bid #${b.id}`}
                    {b.status === 'processing' && (
                      <div style={{ fontSize: 11.5, color: 'var(--ink-3)', marginTop: 2 }}><ReadingLine s={b as any} /></div>
                    )}
                    {b.status === 'failed' && b.error && (
                      <div style={{ fontSize: 11.5, color: 'var(--err)', marginTop: 2, maxWidth: 420 }}>{b.error}</div>
                    )}
                  </td>
                  <td style={tdS} className="num">{b.bid_date || '—'}</td>
                  <td style={tdS}><BidStatusBadge b={b} /></td>
                  <td style={{ ...tdS, textAlign: 'right' }} className="num">{b.status === 'processing' ? '—' : b.line_count}</td>
                  <td style={{ ...tdS, textAlign: 'right' }} className="num">{b.status === 'processing' ? '—' : fmt(b.total_qty)}</td>
                  <td style={{ ...tdS, color: 'var(--ink-2)' }}>
                    {[b.buyer, b.po_number && `PO ${b.po_number}`].filter(Boolean).join(' · ') || <span style={{ color: 'var(--ink-4)' }}>—</span>}
                  </td>
                  <td style={tdS} className="num">{b.shipped_date || <span style={{ color: 'var(--ink-4)' }}>—</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}
