export interface Vendor {
  id: number;
  name: string;
  default_weight_rule: 'per_pallet' | 'aggregated';
  so_count?: number;
}

export interface SO {
  id: number;
  so_number: string;
  vendor: number;
  vendor_name: string;
  vendor_weight_rule: 'per_pallet' | 'aggregated';
  weight_rule: string;
  effective_weight_rule: 'per_pallet' | 'aggregated';
  inbound_date: string;
  outbound_date: string | null;
  /** Tantalum for the whole SO (Decimal string), in `tantalum_unit`; null = not weighed. */
  tantalum_weight: string | null;
  tantalum_unit: 'lb' | 'g';
  note: string;
  created_at: string;
  total_pallet_count: number;
  pallet_record_count: number;
  total_pallet_weight: string;
  total_board_count: number;
  total_board_qty: number | null;
  /** Network Switch pallets are one group, its 清單 on the first (SO.switch_group). */
  switch_group: boolean;
  /** The group's pallets in pallet order ([] when the flag is off or none is a switch). */
  switch_pallet_ids: number[];
  /** The pallet holding the group's 清單, or null. */
  switch_anchor_id: number | null;
}

export interface SODetail extends SO {
  pallets: Pallet[];
  photos: SOPhoto[];
}

export interface SOPhoto {
  id: number;
  so: number;
  image: string;
  image_url: string | null;
  caption: string;
  uploaded_at: string;
}

export interface PalletPhoto {
  id: number;
  image: string;
  image_url: string | null;
  uploaded_at: string;
}

export interface Pallet {
  id: number;
  so: number;
  pallet_seq: number;
  licence_number: string;
  gateload_number: string;
  location: string;
  photo: string | null;
  photo_url: string | null;
  photos: PalletPhoto[];
  in_weight_gross: string;
  actual_weight: string | null;
  out_weight_gross: string | null;
  out_weight_net: string | null;
  material_type: string;
  qty: number;
  /** Sum of this pallet's MPN board_qty, or the legacy value. Read-only. */
  board_qty: number | null;
  /** True when board_qty is the old hand-typed value (the pallet has no MPN rows yet). */
  board_qty_is_legacy: boolean;
  /** Failed chips on this pallet, all chips together (PalletChipNG). */
  ng_qty: number;
  /** Checklist photos of this pallet, discarded excluded. */
  scan_count?: number;
  box_count?: number;
  checklist_count?: number;
  /** Checklist lines still without a qty. */
  checklist_unfilled?: number;
  /** Checklist vs board qty (see ChecklistCheck). Absent on endpoints that don't compute it. */
  checklist_status?: ChecklistCheckStatus;
  created_at: string;
}

/** 'none' no checklist / no boards · 'incomplete' a line lacks model or qty ·
 *  'mismatch' a slot's pieces ≠ its boards, or a part in no BOM · 'ok' everything agrees. */
export type ChecklistCheckStatus = 'ok' | 'mismatch' | 'incomplete' | 'none';

/** GET pallets/<id>/checklist-check/: each chip slot's checklist pieces (NG included) against
 *  Σ boards × qty per board. Alternates in one slot (e.g. Memory) are one row. */
export interface ChecklistCheck {
  status: ChecklistCheckStatus;
  slots: {
    label: string; expected: number; actual: number; diff: number;
    /** 'absent' = no line names it (this batch lacks the chip) — not an error. */
    status: 'ok' | 'mismatch' | 'absent';
    parts: { chip_mpn: string; qty: number }[];
  }[];
  /** Variable-qty modules (RAM sticks): pieces only, never checked. */
  modules: { label: string; actual: number }[];
  /** Lines whose model is in none of the pallet's BOMs (likely a typo). */
  unmatched: { model: string; qty: number }[];
}

export interface Box {
  id: number;
  pallet: number;
  barcode: string;
  note: string;
  created_at: string;
}

export interface BoxSearchResult {
  id: number;
  barcode: string;
  note: string;
  pallet_id: number;
  pallet_label: string;
  so_id: number;
  so_number: string;
}

/** One line of the checklist produced after a pallet's boards are cut. */
export interface Checklist {
  id: number;
  pallet: number;
  /** {pallet barcode}-{n}, composed server-side. */
  barcode: string;
  /** The chip this line counts (MSFT orders); brand/model are copied from it. */
  chip: number | null;
  brand: string;
  model: string;
  qty: number | null;
  /** This line's chips failed the cut (NG); its qty counts as NG for its chip. */
  is_ng: boolean;
  created_at: string;
}

export interface ChecklistSearchResult {
  id: number;
  barcode: string;
  brand: string;
  model: string;
  qty: number | null;
  pallet_id: number;
  pallet_label: string;
  so_id: number;
  so_number: string;
}

export interface MPN {
  id: number;
  name: string;
  part_type: string;
  beforecut_weight: number | null;
  aftercut_weight: number | null;
  /** @deprecated Hand-maintained and redundant — use the derived slot_count / chips_per_board. */
  chip_qty: number | null;
  /** Physical chip slots on one board (interchangeable alternates count once). */
  slot_count?: number;
  /** Chips harvested from ONE board — sum of each slot's per-board qty. */
  chips_per_board?: number;
  cutboard_cost: number | null;
  beforecut_photo_url?: string | null;
  aftercut_photo_url?: string | null;
  board_count?: number;
  /** Boards of this MPN scanned within ONE SO. Present only when the list was
   * fetched with a `so` scope; null/undefined otherwise. */
  so_board_count?: number | null;
  /** Latest board scan date within the scoped SO — the per-SO counterpart to
   * latest_board_date. Present only under a `so` scope. */
  so_latest_board_date?: string | null;
  chip_brands: string[];
  note?: string;
  /** True once we're done harvesting this part number — hidden from the Add-board dropdown. */
  is_finished?: boolean;
  created_at: string;
  latest_board_date?: string | null;
  chips?: Chip[];
}

export interface ChipBrand {
  id: number;
  name: string;
}

export interface Chip {
  id: number;
  mpn: number | null;
  brand: number | null;
  brand_name: string | null;
  chip_mpn: string;
  chip_type: string;
  chip_photo: string | null;
  chip_photo_url: string | null;
  /** BOM qty: how many of this chip sit on ONE board. null = not yet known. */
  qty: number | null;
  /** Chips sharing a slot_group are interchangeable alternates in one board slot. */
  slot_group: string;
  item_group: string;
  /** A plug-in module (RAM stick) whose count per board varies: not a cut slot, billed per
   *  piece at chip_cost from the checklist qty. */
  variable_qty: boolean;
  /** Per-piece cost of a variable-qty module (a Decimal, so it arrives as a string). */
  chip_cost: number | string | null;
  description: string;
  processed_type: string;
  packaging_type: string;
}

export interface PalletChipContainer {
  id: number;
  pallet: number;
  chip: number;
  container_uid: string;
  actual_qty?: number | null;
  chip_mpn?: string;
  processed_type?: string;
  packaging_type?: string;
  qty?: number;
  inventory_qty?: number;
  pallet_seq?: number;
  chip_brand?: string;
  chip_type?: string;
  chip_description?: string;
  chip_item_group?: string;
  chip_slot_group?: string;
}

export interface MPNReportConfig {
  recipient: string;
  cc: string;
  auto_send_enabled: boolean;
  send_time: string;
  updated_at: string;
}

export interface MPNReportStatus {
  id: number;
  sent_at: string;
  sent_to: string;
  cc: string;
  status: 'ok' | 'error';
  error: string;
  triggered_by: 'cron' | 'manual';
}

export interface MPNReportLastSend {
  record: MPNReportStatus | null;
}

export interface PaginatedResult<T> {
  total: number;
  page: number;
  page_size: number;
  results: T[];
}

export interface DashboardStats {
  today_so_count: number;
  pallets_this_month: number;
  daily_counts: { date: string; count: number }[];
  top_vendors: { name: string; pallet_count: number }[];
  recent_pallets: {
    id: number; licence_number: string; pallet_seq: number;
    so_number: string; so_id: number; vendor: string; created_at: string;
  }[];
}

export type User = {
  id: bigint | string;
  username: string;
  first_name: string;
  last_name: string;
  email: string;
  role: string;
};

// ─── Microsoft Recycling API (Buyback) ──────────────────────────────────────
export interface MsftMeta {
  company_codes: { code: string; country: string }[];
  unit_types: string[];
  buyback_unit_types: string[];
  environment: string;
  supplier_id: string;
}

export interface MsftJobInfo {
  id: number;
  so: number;
  so_number: string;
  supplier_job_type: string;
  ms_company_code: string;
  supplier_po_number: string;
  supplier_po_currency: string;
  billing_country: string;
  job_status: string;
  po_document_name: string | null;
  updated_at: string;
}

export interface MsftCreditUnit {
  id: number;
  so: number;
  supplier_unit_id: string;
  unit_type: string;
  date_sold: string | null;
  sale_price: string | null;
  supplier_commission: string | null;
  ms_revenue_share: string | null;
  supplier_po_number: string;
  quantity: number;
  created_at: string;
}

export interface MsftPaymentNotice {
  id: number;
  so: number;
  supplier_po_number: string;
  supplier_po_currency: string;
  ms_invoice_number: string;
  payment_date: string | null;
  payment_amount: string | null;
  payment_amount_usd: string | null;
  created_at: string;
}

export interface MsftApiLog {
  id: number;
  so: number | null;
  report_type: 'credit' | 'podoc' | 'pnr';
  supplier_po_number: string;
  correlation_id: string;
  endpoint: string;
  http_status: number | null;
  request_payload: unknown;
  response: unknown;
  success_count: number;
  error_count: number;
  status: 'ok' | 'error' | 'dryrun';
  error: string;
  created_at: string;
}

/** One board type (MPN) on one pallet, with how many of it. */
export interface PalletMPN {
  id: number;
  pallet: number;
  mpn: number;
  mpn_name: string;
  part_type: string;
  /** Chips on one board of THIS pallet: only the BOM chips its checklist / NG name. */
  chips_per_board: number;
  /** The MPN's full standard BOM. */
  bom_chips_per_board: number;
  board_qty: number | null;
  /** The MPN's BOM chips, flagged by whether this pallet's checklist / NG names them. */
  chips: { id: number; brand_name: string; chip_mpn: string; present: boolean }[];
  /** Checklist lines on this pallet naming a chip of this MPN — removal is blocked while > 0. */
  checklist_use_count: number;
  created_at: string;
}

/** Chips a checklist line may pick, grouped by the pallet's MPNs. */
export interface ChipOptionGroup {
  mpn_id: number;
  mpn_name: string;
  chips: { id: number; brand_name: string; chip_mpn: string; slot_group: string }[];
}

/** SO export row: one (pallet, MPN) with its chip BOM. */
export interface PalletMpnExportRow {
  id: number;
  pallet: number;
  board_qty: number | null;
  created_at: string;
  mpn: Pick<MPN, 'id' | 'name' | 'part_type' | 'cutboard_cost' | 'created_at' | 'chips_per_board'>;
  /** The MPN's full BOM; `present_chip_ids` are the ones this pallet's checklist / NG name. */
  chips: Chip[];
  present_chip_ids: number[];
}

/** Where an MPN's boards are: one row per SO (GET /mpns/<id>/boards-by-so/). */
export interface MpnBoardsBySo {
  mpn_id: number;
  mpn_name: string;
  /** Equals the MPN's board_count. */
  total: number;
  sos: {
    so_id: number;
    so_number: string;
    inbound_date: string | null;
    vendor_name: string;
    pallet_count: number;
    board_qty: number;
    /** Lowest-numbered pallet in the SO holding this MPN — the click-through target. */
    first_pallet_id: number | null;
  }[];
}

/** A pallet's chips grouped by MPN, each with its NG (failed) count — GET/PUT /pallets/<id>/ng/. */
export interface PalletNgGroup {
  mpn_id: number;
  mpn_name: string;
  chips: { id: number; brand_name: string; chip_mpn: string; qty: number }[];
}

/** One row of the export's Inventory sheet — GET /sos/<id>/inventory/. */
export interface InventoryRow {
  pallet_id: number;
  pallet_label: string;
  kind: 'checklist' | 'ng' | 'tantalum';
  /** Checklist barcode, "NG", or "Tantalum". */
  container_uid: string;
  chip_mpn: string;
  /** Checklist brand text, or the chip's brand for NG rows; blank for tantalum. */
  brand: string;
  /** Checklist line date (YYYY-MM-DD); null for NG and tantalum rows. */
  date: string | null;
  processed_type: string;
  packaging_type: string;
  /** Number for chips (null = not filled in yet); text like "73g" for tantalum. */
  qty: number | string | null;
}

/** One distinct chip part number across all MPNs — GET /chips/catalog/ (Add/Edit chip picker). */
export interface ChipCatalogEntry {
  chip_mpn: string;
  brand: number | null;
  brand_name: string;
  chip_type: string;
  item_group: string;
  /** Capacity class of a memory part ('1G', '2G'); '' when the part has a slot of its own. */
  slot_group?: string;
  description: string;
  processed_type: string;
  packaging_type: string;
  variable_qty: boolean;
  chip_cost: string | null;
}
