# Network switch group (交换机合并清单)

Date: 2026-12-10. Status: design, awaiting owner approval.

## Problem

An MSFT order can mix board pallets (PCBA, `Material type` = PCB1) and network-switch
pallets (`Material type` = Network Switch). S05-000657 had 11 switch pallets + 4 board
pallets.

Today every pallet is handled like a board pallet: its own 清單, board types (MPNs) with a
board count, and a per-board check (`Pallet.checklist_check()`: each chip slot × boards).
Switches don't fit that: the floor cuts all switch pallets of an order together, the chips
come out mixed, and only the count of each chip type matters. Forcing them into "33 boards ×
3 chips" made S05-000657 slow to reconcile (DEVICE-MIXED on pallet 11, double counts,
alternates).

## Owner decisions (2026-12-09 / 10)

1. Switch pallets of an order are **one group**, shown as **one row** in the Pallets table by
   default (expandable to the pallets).
2. A switch group has **one 清單** — possibly several pages when there are many chip types.
   Board pallets keep one 清單 each, unchanged.
3. Chips are added to the group from checklist photos, one photo (page) at a time. Chip types
   are mixed; what must be right is **the qty of each chip type**.
4. Each chip type has its own sticker with the qty written under it. **The top-right header
   of a switch sheet is left completely blank** — no board type, no board count, no totals.
   There is no second number to check against: qty accuracy = the reading + the owner's
   review (photo beside the reading), as today.
5. Switch chips are **billed per piece** (each chip type its own price, `Chip.chip_cost`), no
   per-board cut fee.
6. Switches need **no board count**.
7. Existing orders (S05-000657 and every earlier one) and reports already sent must not
   change.
8. Barcodes and the Zebra scanner app must not need changes (my proposal, owner agreed to
   the direction).

## Design

### Turning it on — per order, default off

New field `SO.switch_group` (bool, default False; migration). Set on the SO edit form
("交换机合并清单 / Switch group"). With it off, nothing in this document applies — every
existing order is untouched (decision 7). Migration adds a column only; no data is rewritten.

Switch pallets = the order's pallets whose `material_type`, case-folded, contains `switch`
(`material_type` is free text: "Network Switch", "Switch", "network-switch" all count). The
SO edit form lists which pallets are in the group next to the toggle, so a typo shows. *(My
call.)* The group exists when the flag is on and there is at least one such pallet.

### Where the group's lines live — the anchor pallet

No new barcode entity. The group's 清單 lines are ordinary `Checklist` rows on the
**anchor pallet**: the first switch pallet by pallet order (S05-000657: pallet 1,
05LP00091372). Barcodes stay `{anchor pallet barcode}-{n}`, allocated by `next_index()` /
`compose_barcode()`; page 2 continues the numbering of page 1. The scanner app prints the
group's checklist labels by looking up the anchor pallet, exactly as for any pallet — **no
APK change, no barcode rule change** (decision 8). Box labels stay per pallet.

The other switch pallets hold no checklist lines; their weight, photos, boxes, outbound
weights are unchanged and still per pallet.

### Board type and chips — NETWORK-SWITCH-MIXED

One new catalog MPN `NETWORK-SWITCH-MIXED` (created by data migration or on first use),
all of its chips `variable_qty = True` (Per piece) — the same mechanism DEVICE-MIXED
uses today. The anchor pallet gets a `PalletMPN` for it with `board_qty` blank (so
`Checklist.chip_allowed` passes; it counts 0 boards). Switch pallets get no other PalletMPN.

Because every chip is per piece: no cut slots, no per-board check, each chip billed at its
own `chip_cost` × checklist qty, and the board total of the order counts board pallets only
(decisions 5, 6). The existing export already handles an all-per-piece MPN with 0 boards
(DEVICE-MIXED on S05-000657 pallet 11) — reuse it, don't write a second path.

Chip rows on NETWORK-SWITCH-MIXED are shared by every order that uses it (as all MPN chips
are), so a chip type's price is set once. The existing DCS-7060CX-32S MPN and its chips are
not touched.

### Check

For the anchor pallet of a switch group, `checklist_check()` reports no per-board
mismatches (everything on it is a per-piece module — already "listed, never checked").
The review screen and Pallets table show, per chip type, the summed qty across all pages,
so the owner can compare with the sheets. No red/yellow count mismatch for switch groups.

### Checklist photos

A switch sheet normally carries the anchor pallet's label, so `match_pallet` finds the
anchor and the draft builder knows it is a switch group. If the label names **another switch
pallet** of the same group, the draft moves to the anchor with a yellow warning ("switch
sheets go on pallet 1") — the floor need not know which pallet is the anchor. *(My call.)*
Then:

- Ignore the header (blank anyway): no board groups, no `_infer_groups`, no
  `_mark_alternates`. Every line's part goes to NETWORK-SWITCH-MIXED.
- Parts: existing NETWORK-SWITCH-MIXED chips matched as today (`scan_match.same_part`, known
  parts at `AUTO_PICK`); new parts are pre-ticked and created `variable_qty = True`.
- A new part that already exists on another MPN (DCS-7060CX-32S, DEVICE-MIXED…) copies its
  brand, type, item group and description; its price is copied only from a per-piece copy
  (a per-board chip's 0.100 is a share of a board fee, not a piece price). A switch chip with
  no price is shown yellow in the review and on the MPN page — a blank price bills $0.
  *(My call.)*
- Lines are placed by their sticker number as today; a second page simply has higher
  numbers. Never overwrite / delete existing rows (existing `apply_draft` rules).
- No board-count field or yellow `board_qty` in the review.
- Label weight: the label on a switch sheet shows the anchor pallet's weight — compare to
  the anchor only, as today.
- Undo, NG lines (`不良 N`), corrections, bids/stock: unchanged.

`apply_draft` stays the single writer; `preview_check` still runs `checklist_check()`.

### Pallets table (frontend)

With the flag on, switch pallets collapse into one summary row by default: "Network Switch ·
N pallets", total in-weight / out-weights, pallet qty, boards "—", NG total, and the
upload-checklist / checklist actions for the anchor. Click to expand the member pallets
(their own rows, actions unchanged). Board pallets are listed as now. The header totals
(Pallets 15, Boards …) are computed as today.

Boards tab: switch pallets don't appear (no board types).

### Exports

Same workbook. Switch chips appear on the anchor pallet in per-pallet sheets.

- **Activity Based Processing Cost** (where the money is): one block for the switch group,
  built like DEVICE-MIXED's today, titled **NETWORK-SWITCH-MIXED** (owner, 2026-12-10) —
  one "Per piece" row per chip type, qty × `chip_cost`. DEVICE-MIXED keeps its role: the
  catch-all for other unnamed mixed devices on board pallets; switch parts never go there
  on a switch-group order.
- **Processing chips** (a qty record, no prices): switch chips are counted per part like any
  other chip; a part that is also on a board of the same order adds into the same line, as
  DEVICE-MIXED parts do today (owner: MSFT doesn't price by capacity, only qty must be right).
  *(My call.)*
- **Processing PCB / Board BOM**: NETWORK-SWITCH-MIXED is listed like DEVICE-MIXED today
  (Part Qty 0 / "NA" per part), so its chip total is visible there (owner, 2026-12-10).

Nothing changes for orders without the flag.

## Non-goals

- No new barcode format, no scanner/APK change, no new endpoint for the scanner.
- No change to existing orders, existing MPNs (DCS-7060CX-32S, DEVICE-MIXED) or past exports.
- No header-total cross-check on switch sheets (owner: header blank).
- No board count for switches.

## Open — builder's calls (sensible defaults, flag in the PR)

- Turning the flag on for an order that already has switch checklist lines on several
  pallets: refuse with a message (lines must be on the anchor) rather than move rows.
- Changing which pallet is the anchor once lines exist (e.g. pallet 1 deleted): refuse while
  the anchor holds lines.
- Exact summary-row columns and wording in the Pallets table.
