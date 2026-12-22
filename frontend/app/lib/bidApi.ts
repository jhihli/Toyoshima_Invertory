'use client';
/**
 * Bids (chips sold to a buyer) and the chip stock they draw from. Kept out of api.ts on
 * purpose (that file carries local-only code in the owner's checkout).
 */
import { getSession } from 'next-auth/react';
import { apiGet, apiPost } from '@/app/lib/api';
import type { ScanQueue } from '@/app/lib/checklistScanApi';

const API = process.env.NEXT_PUBLIC_Django_API_URL || 'http://localhost:8000';

export type BidStatus = 'processing' | 'ready' | 'failed' | 'reserved' | 'shipped' | 'discarded';
export type BidMatch = 'exact' | 'alias' | 'prefix' | 'near' | 'none' | 'owner' | '';

export interface BidAlloc { checklist_id: number; qty: number }

export interface BidDraftLine {
  uid: string;
  line_number: number | null;
  mpn_text: string;
  qty: number | null;
  manufacturer: string;
  item_group: string;
  description: string;
  /** "part read as A / B" when two strips of the screenshot disagreed. */
  conflict: string;
  mpn_alternatives: string[];
  part_key: string | null;
  part: string;
  match: BidMatch;
  /** Why the line matched this way (shown on hovering the match badge). */
  match_note?: string;
  suggestions: { key: string; part: string }[];
  /** Take from this SO first (then first-in-first-out); '' = first-in-first-out only. */
  prefer_so?: string;
  /** The owner's fixed picks: exactly this many from that container (0 = never from it). The
   *  rest of the line is filled automatically. */
  pins?: BidAlloc[];
  /** 'manual' when the line has pins (derived by the server). */
  alloc_mode: 'auto' | 'manual';
  /** What the line takes — derived by the server from pins + auto-fill. */
  allocations: BidAlloc[];
}

export interface BidDraft { total: number | null; lines: BidDraftLine[] }

export interface BidCheck {
  errors: string[];
  warnings: string[];
  sum: number;
  lines: Record<string, { errors: string[]; in_stock: number; allocated: number; yellow: boolean }>;
}

export interface Container {
  checklist_id: number; barcode: string;
  so_id: number; so_number: string;
  pallet_id: number; pallet_seq: number; pallet_label: string;
  qty: number; sold: number; shipped: number; available: number;
}

export interface PickRow {
  line_number: number | null; mpn_text: string; part: string;
  so_number: string; pallet_seq: number; pallet_label: string;
  barcode: string; container_qty: number; take: number; left: number;
}

/** Page 1 of the pick list: one buyer line, split by the SO(s) it is taken from. */
export interface SheetLine {
  mpn_text: string; manufacturer: string; part: string; qty: number | null; take: number;
  /** The part only nearly matched the buyer's text (check it). */
  yellow: boolean;
  groups: {
    so_number: string; take: number;
    pallets: { seq: number; label: string }[];
    so_before: number | null; so_after: number | null;
  }[];
  total_before: number | null; total_after: number | null;
}

/** `earlier`: what each earlier bid took ({bid id: qty}); `harvested` = before + Σ earlier.
 *  Both absent in snapshots frozen before the ledger existed (then harvested = before). */
export interface SnapshotRow {
  key: string; part: string; manufacturer: string; item_group: string; description: string;
  before: number; removed: number; after: number;
  harvested?: number; earlier?: Record<string, number>;
  sos: { so_number: string; before: number; removed: number; after: number; harvested?: number; earlier?: Record<string, number> }[];
}

/** `parts`: the bid's part keys in its Bid lines order. */
export interface LedgerBid { id: number; name: string; status: string; reserved_at: string | null; shipped_date: string | null; parts?: string[] }

/** Stock of every part just before / after this bid, frozen when it was confirmed, with the
 *  bids confirmed before it (`history`, oldest first). */
export interface BidSnapshot {
  at: string; before: number; removed: number; after: number; harvested?: number;
  history?: LedgerBid[]; parts: SnapshotRow[];
}

/** Live ledger over all reserved / shipped bids: harvested − Σ bids = available. */
export interface Ledger {
  bids: LedgerBid[];
  parts: {
    key: string; part: string; manufacturer: string; item_group: string;
    harvested: number; available: number; removed: Record<string, number>;
    sos: { so_number: string; harvested: number; available: number; removed: Record<string, number> }[];
  }[];
}

export interface Bid {
  id: number; name: string; bid_date: string | null;
  buyer: string; po_number: string; note: string;
  status: BidStatus; is_stale: boolean;
  image_url: string | null; error: string; attempts: number; model: string;
  created_at: string; updated_at: string;
  processing_started_at: string | null;
  reserved_at: string | null; shipped_date: string | null;
  line_count: number; total_qty: number;
  /** Processing log, oldest first. */
  log: { at: string; level: 'info' | 'ok' | 'warn' | 'error'; msg: string }[];
  queue?: ScanQueue | null;
  // detail only
  draft?: BidDraft | null;
  check?: BidCheck | null;
  containers?: Record<string, Container[]>;
  parts?: { key: string; part: string; available: number }[];
  pick_list?: PickRow[];
  /** While under review: what the current draft would take (nothing reserved yet). */
  draft_pick_list?: PickRow[];
  /** Page 1 data: per buyer line, which SO / pallets, before → after (draft: live; confirmed: snapshot). */
  sheet?: SheetLine[];
  snapshot?: BidSnapshot | null;
  /** Current status of each bid in snapshot.history (column headers). */
  history_status?: Record<string, string>;
  transcription?: unknown;
}

export interface StockPart {
  key: string; part: string; manufacturer: string; item_group: string;
  description: string; chip_type: string;
  harvested: number; reserved: number; shipped: number; available: number; containers: number;
  sos: { so_id: number; so_number: string; harvested: number; reserved: number; shipped: number;
         available: number; containers: number }[];
}

async function send<T>(method: string, path: string, body: FormData | object): Promise<T> {
  const session = await getSession() as any;
  const token = session?.accessToken;
  const isForm = body instanceof FormData;
  const headers: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};
  if (!isForm) headers['Content-Type'] = 'application/json';
  const res = await fetch(`${API}/product${path}`, {
    method, headers, body: isForm ? body : JSON.stringify(body),
  });
  if (!res.ok) {
    const err = await res.text().catch(() => 'Unknown error');
    throw new Error(`${method} ${path} failed (${res.status}): ${err}`);
  }
  return res.json();
}

export const bidApi = {
  list: () => apiGet<Bid[]>('/bids/'),
  get: (id: number) => apiGet<Bid>(`/bids/${id}/`),
  upload: (file: File) => {
    const form = new FormData();
    form.append('image', file);
    return send<Bid>('POST', '/bids/', form);
  },
  createManual: (name?: string) => apiPost<Bid>('/bids/', name ? { name } : {}),
  update: (id: number, d: Partial<Pick<Bid, 'name' | 'bid_date' | 'buyer' | 'po_number' | 'note'>>) =>
    send<Bid>('PATCH', `/bids/${id}/`, d),
  saveDraft: (id: number, draft: BidDraft) => apiPost<Bid>(`/bids/${id}/draft/`, { draft }),
  confirm: (id: number, draft: BidDraft) => apiPost<Bid>(`/bids/${id}/confirm/`, { draft }),
  unreserve: (id: number) => apiPost<Bid>(`/bids/${id}/unreserve/`, {}),
  ship: (id: number, d: { shipped_date: string; buyer?: string; po_number?: string }) =>
    apiPost<Bid>(`/bids/${id}/ship/`, d),
  discard: (id: number) => apiPost<Bid>(`/bids/${id}/discard/`, {}),
  retry: (id: number) => apiPost<Bid>(`/bids/${id}/retry/`, {}),
  inventory: () => apiGet<StockPart[]>('/bids/inventory/'),
  ledger: () => apiGet<Ledger>('/bids/ledger/'),
  part: (key: string) => apiGet<{ part: string; containers: Container[] }>(`/bids/inventory/?part=${encodeURIComponent(key)}`),
};
