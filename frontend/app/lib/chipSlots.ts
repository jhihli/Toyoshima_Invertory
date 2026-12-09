import type { Chip, MPN } from '@/interface/IDatatable';

/**
 * A board MPN has a fixed number of chip SLOTS. One slot can be filled by any one of
 * several interchangeable parts — e.g. SP#789124-001 has 3 slots (FPGA, PCH, and one
 * DRAM slot that any of 5 part numbers can fill), not 5 chips.
 *
 * Chips sharing a non-empty `slot_group` are alternates for the same slot. Everything
 * downstream (chip-cut cost, Chip Total Qty, Board BOM columns) counts SLOTS, not chips.
 *
 * There are two grouping levels and they are NOT the same:
 *
 *  - Per-MPN slot (`buildSlots`) — used by Board BOM, Processing PCB, Activity Based,
 *    Service_Cost. The memory slot has 3 alternates on SP#0WW9TT, 5 on SP#789124-001,
 *    1 on B600GG1.
 *  - SO-wide slot union (`buildGlobalSlots`) — used by Processing chips only. It unions
 *    the memory slot across every MPN into a single row.
 */

export const CIRCULAR_CENTER = 'CHI90';
export const HARVEST_STATE = 'Residual PCBA Attached';
/** Container UID marking chips that failed the cut. Their qty is the "Chips failed" total. */
export const NG_UID = 'NG';

export const ITEM_GROUP_OPTIONS = [
  { value: '', label: '—' },
  { value: 'Controller', label: 'Controller' },
  { value: 'Memory', label: 'Memory' },
  { value: 'FPGA', label: 'FPGA' },
  { value: 'Capacitor', label: 'Capacitor' },
];

/**
 * Memory slot groups are named by CAPACITY CLASS ('1G', '2G', …), not 'Memory': memory
 * chips of the same capacity are mixed after cutting and counted per class, and the
 * checklist-photo reader reconciles them that way. Nothing is pre-filled any more —
 * tagging a chip Memory doesn't say which class it is. Picking a known part from the
 * catalog copies that part's class instead.
 */
export const SLOT_GROUP_PLACEHOLDER = 'blank = own slot · memory: 1G / 2G';

/** chip_mpn is free text and already carries I/1 and S/5 typos — never key off it raw. */
export const normalizeChipMpn = (s: string | null | undefined) =>
  (s ?? '').trim().replace(/\s+/g, ' ').toUpperCase();

/** BOM qty of a chip on ONE board. Blank (not yet entered) counts as 1. */
export const qtyPerBoard = (c: Chip) => c.qty ?? 1;

/** Variable-qty modules (RAM sticks) never share a slot, even when tagged Memory. */
const group = (c: Chip) => (c.variable_qty ? '' : (c.slot_group ?? '').trim());

/** A memory capacity class ('1G', '2G', '512M') — same rule as the server's capacity_class. */
export const isCapacityClass = (g: string) => /^\s*\d+(\.\d+)?\s*[GMT]\s*B?\s*$/i.test(g);

/** Per-MPN slot key: same slot_group on the same MPN => one slot. Blank => its own slot.
 *  Memory classes on one board are its one memory position (841631-001-X takes 1G or 2G
 *  chips), so they share a slot here. */
export const mpnSlotKey = (c: Chip) =>
  group(c) ? (isCapacityClass(group(c)) ? 'mem' : `g:${group(c)}`) : `c:${c.id}`;

/**
 * SO-wide slot key: unions the same slot_group ACROSS MPNs. Blank slot_group falls back
 * to the chip MPN, so SLKM8 appearing on 6 board MPNs still collapses to one row.
 */
export const globalSlotKey = (c: Chip) =>
  group(c) ? groupKey(group(c), c.chip_mpn) : `m:${normalizeChipMpn(c.chip_mpn)}`;

/** Processing chips bills all memory as ONE line: every capacity class (1G, 2G, …) shares a
 *  key, while each chip keeps its own class for the pallet count check. Any other group
 *  (SLKM8 or SR3HG in one PCH position) is still one slot on the board, but each part number
 *  bills on its own line — `m:` + the part, like an ungrouped chip. */
function groupKey(g: string, chipMpn: string) {
  return isCapacityClass(g) ? 'g:MEMORY' : `m:${normalizeChipMpn(chipMpn)}`;
}

export interface Slot {
  key: string;
  chips: Chip[];
  /** Distinct chip MPNs filling this slot, in insertion order. */
  chipMpns: string[];
  /** Slash-joined chipMpns — how the slot renders in every sheet. */
  label: string;
  /** How many chips this slot contributes per board (normally 1). */
  qtyPerBoard: number;
  /** A variable-qty module (RAM stick): its count per board varies, so it is no cut slot and
   *  its qtyPerBoard is meaningless — sheets show "NA" and bill it per piece. */
  variable: boolean;
}

/** Per-MPN slots. Chips are sorted by id so slash-join order follows insertion order. */
export function buildSlots(chips: Chip[] | null | undefined): Slot[] {
  const ordered = [...(chips ?? [])].sort((a, b) => a.id - b.id);
  const slots = new Map<string, Slot>();

  for (const c of ordered) {
    const key = mpnSlotKey(c);
    let slot = slots.get(key);
    if (!slot) {
      slot = { key, chips: [], chipMpns: [], label: '', qtyPerBoard: 0, variable: !!c.variable_qty };
      slots.set(key, slot);
    }
    slot.chips.push(c);
    const mpn = (c.chip_mpn ?? '').trim();
    if (mpn && !slot.chipMpns.includes(mpn)) slot.chipMpns.push(mpn);
    // Alternates share a slot, so the slot contributes the max of their per-board qty,
    // not the sum — only one of them is physically present on any given board.
    slot.qtyPerBoard = Math.max(slot.qtyPerBoard, qtyPerBoard(c));
  }

  for (const slot of slots.values()) slot.label = slot.chipMpns.join('/');
  return [...slots.values()];
}

/** Number of physical chip slots on one board of this MPN. The chip-cut cost divisor.
 *  Variable-qty modules are priced per piece, so they are not slots. */
export const slotCount = (chips: Chip[] | null | undefined) =>
  buildSlots(chips).filter(s => !s.variable).length;

/** Total chips harvested from ONE board of this MPN. Board BOM's "Chip Total Qty.".
 *  Fixed chips only — a variable-qty module has no per-board count. */
export const bomTotalQty = (chips: Chip[] | null | undefined) =>
  buildSlots(chips).reduce((n, s) => n + (s.variable ? 0 : s.qtyPerBoard), 0);

/** Kinds of part harvested from one board — Processing PCB's "Chip types per board". Unlike
 *  bomTotalQty, a variable-qty module counts (once): it is still a part taken off the board. */
export const chipTypesPerBoard = (chips: Chip[] | null | undefined) =>
  buildSlots(chips).reduce((n, s) => n + (s.variable ? 1 : s.qtyPerBoard), 0);

export interface MpnEntry {
  /** Only these fields are read; the export passes the lite MPN from /pallet-mpns/. */
  mpn: Pick<MPN, 'id' | 'name' | 'part_type' | 'cutboard_cost'>;
  chips: Chip[];
  /** Boards of this MPN in the SO being exported. */
  boardCount: number;
  latestDate: string;
}

export interface GlobalSlot {
  key: string;
  /** Union of every alternate seen for this slot across all MPNs, slash-joined. */
  label: string;
  /** The individual alternate chip MPNs that make up this slot (label === chipMpns.join('/')).
   *  Kept separate so the export can build a per-alternate SUMIFS without re-splitting the label. */
  chipMpns: string[];
  /** Chips harvested: sum over MPNs of (boards of that MPN x the slot's per-board qty). */
  processedQty: number;
  /** Chips that failed the cut: sum of NG-container counts. */
  failedQty: number;
  date: string;
  chipIds: Set<number>;
}

/**
 * SO-wide slot union, for the Processing chips sheet.
 *
 * `processedQty` is DERIVED from board counts, never read from a stored quantity — that
 * is the whole point of the redesign. `failedQty` comes from containers whose UID is the
 * literal string "NG".
 *
 * A part cannot be an interchangeable alternate on one board and a standalone slot on
 * another — it is the same physical part either way. So if a chip MPN carries a slot group
 * ANYWHERE in the SO, an untagged copy of it elsewhere joins that group too. Without this,
 * one chip missing its Item Group silently splits the memory line into two billing rows.
 */
export function buildGlobalSlots(
  entries: MpnEntry[],
  ngQtyByChipId: Map<number, number> = new Map(),
): GlobalSlot[] {
  const out = new Map<string, GlobalSlot>();
  // Biggest MPN first, so a slot's alternates are labelled in a stable, sensible order.
  const ordered = [...entries].sort((a, b) => b.boardCount - a.boardCount);

  // Which slot group each chip MPN is known to belong to, learned across the whole SO.
  const groupOfChipMpn = new Map<string, string>();
  for (const entry of ordered) {
    for (const c of entry.chips ?? []) {
      const g = group(c);
      const m = normalizeChipMpn(c.chip_mpn);
      if (g && m && !groupOfChipMpn.has(m)) groupOfChipMpn.set(m, g);
    }
  }

  for (const entry of ordered) {
    for (const slot of buildSlots(entry.chips)) {
      // Keyed per chip (every memory class shares the one memory line). An untagged chip adopts the group its MPN uses elsewhere — a
      // per-piece copy too (JY995 loose on DEVICE-MIXED is the same part as the 1G JY995 on a
      // switch board), or the part would get a second Processing chips row and count twice.
      const touched = new Set<GlobalSlot>();
      for (const c of slot.chips) {
        const adopted = group(c) ? null : groupOfChipMpn.get(normalizeChipMpn(c.chip_mpn));
        const key = adopted ? groupKey(adopted, c.chip_mpn) : globalSlotKey(c);
        let gs = out.get(key);
        if (!gs) {
          gs = { key, label: '', chipMpns: [], processedQty: 0, failedQty: 0, date: '', chipIds: new Set() };
          out.set(key, gs);
        }
        const mpn = (c.chip_mpn ?? '').trim();
        if (mpn && !gs.chipMpns.includes(mpn)) gs.chipMpns.push(mpn);
        gs.label = gs.chipMpns.join('/');
        gs.chipIds.add(c.id);
        touched.add(gs);
      }
      for (const gs of touched) {
        gs.processedQty += entry.boardCount * slot.qtyPerBoard;
        if (entry.latestDate > gs.date) gs.date = entry.latestDate;
      }
    }
  }

  for (const gs of out.values()) {
    for (const id of gs.chipIds) gs.failedQty += ngQtyByChipId.get(id) ?? 0;
  }
  return [...out.values()];
}
