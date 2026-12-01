'use client';
import React from 'react';
import { Badge } from '@/app/ui/components';
import type { Bid } from '@/app/lib/bidApi';

export const fmt = (n: number | null | undefined) => (n == null ? '—' : n.toLocaleString());

export function BidStatusBadge({ b }: { b: Pick<Bid, 'status' | 'is_stale' | 'queue'> }) {
  switch (b.status) {
    case 'processing':
      if (b.is_stale) return <Badge tone="err">Stuck</Badge>;
      if (b.queue?.status === 'waiting') return <Badge tone="warn">Waiting</Badge>;
      return <Badge tone="blue">Reading…</Badge>;
    case 'ready': return <Badge tone="warn">To review</Badge>;
    case 'failed': return <Badge tone="err">Failed</Badge>;
    case 'reserved': return <Badge tone="ok">Reserved · 已扣库存</Badge>;
    case 'shipped': return <Badge tone="ink">Shipped · 已出货</Badge>;
    default: return <Badge>Discarded</Badge>;
  }
}

/** Small stat tile used on the inventory tab and the bid header. */
export function Stat({ label, value, tone }: { label: string; value: React.ReactNode; tone?: 'ok' | 'warn' | 'err' }) {
  const color = tone === 'ok' ? 'var(--accent-2)' : tone === 'warn' ? 'var(--warn)' : tone === 'err' ? 'var(--err)' : 'var(--ink)';
  return (
    <div style={{ padding: '12px 16px', minWidth: 0 }}>
      <div style={{ fontSize: 10.5, letterSpacing: '0.08em', textTransform: 'uppercase', color: 'var(--ink-3)' }}>{label}</div>
      <div className="num" style={{ fontSize: 20, marginTop: 4, color, letterSpacing: '-0.01em' }}>{value}</div>
    </div>
  );
}

export const panel: React.CSSProperties = {
  border: '1px solid var(--hair)', borderRadius: 3, background: 'var(--surface)',
};

export const iconBtn: React.CSSProperties = {
  display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
  width: 28, height: 28, background: 'transparent', border: '1px solid var(--hair)',
  borderRadius: 4, cursor: 'pointer', color: 'var(--ink-3)', padding: 0,
};

const svg = (d: React.ReactNode, size = 14) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">{d}</svg>
);
export const CameraIcon = () => svg(<><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z" /><circle cx="12" cy="13" r="4" /></>);
export const PlusIcon = () => svg(<><line x1="12" y1="5" x2="12" y2="19" /><line x1="5" y1="12" x2="19" y2="12" /></>, 13);
export const DownloadIcon = () => svg(<><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="7 10 12 15 17 10" /><line x1="12" y1="15" x2="12" y2="3" /></>);
export const TruckIcon = () => svg(<><rect x="1" y="3" width="15" height="13" /><polygon points="16 8 20 8 23 11 23 16 16 16 16 8" /><circle cx="5.5" cy="18.5" r="2.5" /><circle cx="18.5" cy="18.5" r="2.5" /></>);
export const TrashIcon = () => svg(<><polyline points="3 6 5 6 21 6" /><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" /></>, 13);
export const ChevronIcon = ({ open }: { open: boolean }) => (
  <span style={{ display: 'inline-flex', transform: open ? 'rotate(90deg)' : 'none', transition: 'transform .12s' }}>
    {svg(<polyline points="9 18 15 12 9 6" />, 12)}
  </span>
);
export const ImageIcon = () => svg(<><rect x="3" y="3" width="18" height="18" rx="2" /><circle cx="8.5" cy="8.5" r="1.5" /><polyline points="21 15 16 10 5 21" /></>);
export const SearchIcon = () => svg(<><circle cx="11" cy="11" r="8" /><line x1="21" y1="21" x2="16.65" y2="16.65" /></>, 13);
export const RefreshIcon = () => svg(<><polyline points="23 4 23 10 17 10" /><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" /></>, 13);
