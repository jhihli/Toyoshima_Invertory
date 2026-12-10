# Network Switch Group Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An MSFT order with `switch_group` on treats its Network Switch pallets as one group: one 清單 on the anchor pallet, every chip per piece on NETWORK-SWITCH-MIXED, one collapsed row in the Pallets table, billed per piece in the export and listed in Processing PCB / Board BOM like DEVICE-MIXED.

**Architecture:** One SO flag + two SO helpers (switch pallets, anchor) are the single source of truth; the API exposes them, the frontend only reads them. The photo-scan draft gets a switch path that reuses the existing mixed-board (DEVICE-MIXED) path with a fixed MPN. `checklist_check()` and the export already handle an all-per-piece MPN with 0 boards (DEVICE-MIXED), so the export needs no change.

**Tech Stack:** Django 5.1 + DRF (backend/server), Next.js 14 TypeScript (frontend), ExcelJS export.

**Spec:** `docs/superpowers/specs/2026-12-10-network-switch-group-design.md`

## Global Constraints

- Flag off (default) ⇒ behaviour byte-for-byte unchanged; existing orders, MPNs (DCS-7060CX-32S, DEVICE-MIXED) and exports untouched.
- MPN name, exact: `NETWORK-SWITCH-MIXED`. Activity Based block is titled with that name.
- Switch pallet = `material_type.casefold()` contains `switch`. Anchor = lowest `pallet_seq` switch pallet.
- Barcodes only via `Checklist.next_index()` / `compose_barcode()`; no scanner/APK change.
- `apply_draft` stays the single writer; no second reconciliation (reuse `checklist_check()`).
- A per-board chip's `chip_cost` is never copied as a piece price; only a `variable_qty` chip's.
- `frontend/app/(main)/sos/[id]/page.tsx` and `frontend/app/lib/api.ts` are skip-worktree with local-only MSFT code: commit them only as stripped copies (`git show HEAD:path` → apply the same edit → `git hash-object -w --no-filters` → `git update-index --cacheinfo` → re-set `--skip-worktree`; the staged blob must have no `canMsft` / `MsftReportPanel` / `api.msft`).
- Backend tests: `cd backend/server && venv/Scripts/python.exe manage.py test product`. Frontend has no unit tests: verify with `npx tsc --noEmit` and `npm run build`.
- Migration ⇒ deploy needs `--migrate`: ask the owner before running it.

## Review Focus

1. Switch sheet labelled with a non-anchor switch pallet → draft lands on the anchor with a yellow warning (Task 2 test).
2. Flag on, but the sheet is from a board (PCB1) pallet of the same order → normal board flow, unchanged (Task 2 test).
3. Second page of the switch 清單 (stickers 9–14 after 1–8 already confirmed) → fills/creates rows 9–14, never touches 1–8 (Task 2 test).
4. Turning the flag on when switch lines already sit on several pallets, or deleting/retyping the anchor while it holds lines → 400 with a message, nothing moved (Task 1 tests).
5. Order with flag on but no switch pallets → no group, no collapsed row, scans behave as boards (Task 1 test on `switch_anchor() is None`; Task 4 renders no group row).

---

### Task 1: SO flag, group helpers, NETWORK-SWITCH-MIXED, API

**Files:**
- Modify: `backend/server/product/models.py` (SO, near line 32–88; module constant near the top)
- Create: `backend/server/product/migrations/0061_so_switch_group.py` (AddField + RunPython `get_or_create` the MPN, reverse = noop)
- Modify: `backend/server/product/serializer.py` (SOSerializer ~256, PalletSerializer ~61)
- Modify: `backend/server/product/views.py:380-390` (pallet update/delete)
- Test: `backend/server/product/tests.py` (new `SwitchGroupModelTests`)

**Interfaces — Produces:**
- `SWITCH_MPN_NAME = 'NETWORK-SWITCH-MIXED'` in `product/models.py`
- `SO.switch_group: BooleanField(default=False)`
- `Pallet.is_switch -> bool` (property: `'switch' in (material_type or '').casefold()`)
- `SO.switch_pallets() -> list[Pallet]` (switch pallets ordered by `pallet_seq`; `[]` when flag off)
- `SO.switch_anchor() -> Pallet | None` (first of `switch_pallets()`)
- `MPN.switch_mpn() -> MPN` (classmethod, `get_or_create(name=SWITCH_MPN_NAME)`)
- `SO.switch_group_problem(pallets=None) -> str | None` — reason the group would be invalid: switch lines with content on a non-anchor switch pallet. `pallets` = the would-be pallet list (for update/delete checks).
- API: SO read/write `switch_group`; SO read-only `switch_pallet_ids: number[]`, `switch_anchor_id: number | null`.

- [ ] **Step 1: Write failing tests** in `SwitchGroupModelTests`:
  - `test_switch_pallets_by_material_type_and_anchor_is_lowest_seq`: SO with pallets seq 1 'PCB1', 2 'Network Switch', 3 'switch', 4 'NETWORK-SWITCH' → flag off: `switch_pallets() == []`, `switch_anchor() is None`; flag on: seqs `[2, 3, 4]`, anchor seq 2.
  - `test_flag_on_without_switch_pallets_has_no_anchor`: only PCB1 pallets → `switch_anchor() is None`.
  - `test_switch_mpn_exists_after_migration`: `MPN.objects.filter(name='NETWORK-SWITCH-MIXED').exists()`; `MPN.switch_mpn()` twice returns the same id.
  - `test_turning_flag_on_refused_when_lines_on_two_switch_pallets`: lines with model on seq 2 and seq 3 → `PATCH /product/sos/<id>/ {switch_group: true}` → 400, body mentions the pallet; flag still False.
  - `test_anchor_change_refused_while_anchor_holds_lines`: flag on, anchor (seq 2) has a filled line → `PATCH` pallet seq 2 `material_type='PCB1'` → 400; `DELETE` pallet seq 2 → 400; `PATCH` a seq-1 PCB1 pallet to 'Network Switch' (would become anchor) → 400.
  - `test_so_api_exposes_group`: GET SO detail → `switch_group`, `switch_pallet_ids == [p2.id, p3.id, p4.id]`, `switch_anchor_id == p2.id`.
- [ ] **Step 2: Run** `venv/Scripts/python.exe manage.py test product.tests.SwitchGroupModelTests` → FAIL (no field).
- [ ] **Step 3: Implement** the model members, migration (`makemigrations` then add the RunPython), serializer fields (`switch_group` writable; validation via `switch_group_problem` when turning on), and the anchor-change guard in the pallet update (simulate the new material_type) and delete views — 400 `{"error": <reason>}`.
- [ ] **Step 4: Run** the class, then the whole `product` suite → all PASS.
- [ ] **Step 5: Commit** `feat(switch-group): SO flag, switch pallets/anchor, NETWORK-SWITCH-MIXED MPN`

### Task 2: Photo-scan switch path

**Files:**
- Modify: `backend/server/product/scan_draft.py` — `build_draft` (pallet pick ~266–284, groups ~305–340), `Catalog.__init__` (~66–87), `apply_draft` chip create (~988–991)
- Test: `backend/server/product/tests_scan_draft.py` (new `SwitchGroupDraftTests`, own fixture: SO with flag on, pallets seq 1 PCB1, seq 2 & 3 'Network Switch'; catalog: DCS-7060CX-32S with per-board chips `BCM56960B1KFSBG` (brand Broadcom, chip_type 'Switch ASIC', item_group 'Controller', description 'Broadcom StrataXGS Tomahawk', chip_cost 0.1) and per-piece `RAM-8G-PC3` (variable_qty, chip_cost 2.8, description '8GB DDR3 (PC3) RAM Memory Module'); DEVICE-MIXED with per-piece `NQ356`)

**Interfaces:**
- Consumes: `SO.switch_anchor()`, `SO.switch_pallets()`, `Pallet.is_switch`, `MPN.switch_mpn()` (Task 1)
- Produces: draft `switch: bool` key (always present; False outside the switch path); new-chip dicts on the switch MPN carry `chip_type`, `description`, `chip_cost` (str or None); `apply_draft` writes those three when present.

- [ ] **Step 1: Write failing tests:**
  - `test_switch_sheet_all_parts_on_network_switch_mixed_per_piece`: header_groups `[]`, lines BCM56960B1KFSBG 330, RAM-8G-PC3 29, NQ356 5, NEWPART1 7, label = anchor → `d['switch'] is True`; `[m['name'] for m in d['mpns']] == ['NETWORK-SWITCH-MIXED']`; every new chip `apply and variable_qty`; `d['errors'] == []`; no warning containing 'No board types'.
  - `test_header_written_on_a_switch_sheet_is_ignored`: header_groups `[{'mpn_text': 'DCS-7060CX-32S', 'board_qty': 33, ...}]` → still only NETWORK-SWITCH-MIXED, `board_qty is None`.
  - `test_new_switch_chip_copies_details_but_only_a_per_piece_price`: BCM56960B1KFSBG chip → brand 'Broadcom', chip_type 'Switch ASIC', item_group 'Controller', description copied, `chip_cost is None`, note contains 'no price'; RAM-8G-PC3 → `chip_cost == '2.8000'` (or numeric equal 2.8), no 'no price' note.
  - `test_switch_sheet_with_another_switch_pallets_label_goes_to_the_anchor`: label = seq 3's → `d['pallet_id'] == anchor.id`, a warning mentions the anchor's licence.
  - `test_board_pallet_sheet_on_a_switch_order_is_unchanged`: label = seq 1 (PCB1) → `d['switch'] is False`, header groups handled as before (DCS header → DCS MPN).
  - `test_apply_switch_draft`: apply → anchor has PalletMPN NETWORK-SWITCH-MIXED `board_qty None`; new Chip rows `variable_qty=True` with copied fields; every filled line has a chip; `anchor.checklist_check()['status'] == 'ok'` and `slots == []`; seq 3 has no lines/PalletMPNs.
  - `test_second_page_continues_after_the_first`: confirm page 1 (stickers 1–4), then page 2 transcription with stickers 5–7 → rows 5–7 created with barcodes `{anchor}-5..7`, rows 1–4 unchanged (`_state` equal).
  - `test_flag_off_switch_material_pallet_uses_the_board_flow`: same fixture with `switch_group=False` → `d['switch'] is False` and the existing `_infer_groups` result (DEVICE-MIXED catch-all) appears.
- [ ] **Step 2: Run** `venv/Scripts/python.exe manage.py test product.tests_scan_draft.SwitchGroupDraftTests` → FAIL.
- [ ] **Step 3: Implement.**
  - Pallet pick: after a pallet is found, if `so.switch_group` and `pallet.is_switch` and the anchor exists and `pallet != anchor`: `pallet = anchor`, warning `"Switch sheets go on {anchor licence} (the switch group's first pallet); moved there."`. `switch = so.switch_group and pallet is not None and pallet == so.switch_anchor()`.
  - Groups: when `switch`, skip `groups_in` and `_infer_groups`; build one group `{'mpn_id': MPN.switch_mpn().id, 'mpn_text': SWITCH_MPN_NAME, 'mpn_confidence': 'high', 'mixed': True, 'board_qty': None, 'board_qty_confidence': 'high', 'items': [one per distinct line part]}` and run it through the same block as inferred mixed groups (key `f"m{mpn_id}"`, `inferred=True`, `mixed=True`, new chips ticked `variable_qty`). Extract that block into `_mixed_group(g, ...)` so both callers share it rather than copying it.
  - `Catalog`: also keep per fuzzy key `chip_type`, `description` (first non-blank) and `piece_cost` (first non-null `chip_cost` of a `variable_qty` chip). For each new chip on the switch MPN set `chip_type`, `description`, `chip_cost=str(piece_cost) or None`; note `'no price yet — bills $0'` when None.
  - `apply_draft` `Chip.objects.create(...)`: add `chip_type=(c.get('chip_type') or '')[:100]`, `description=c.get('description') or ''`, `chip_cost=c.get('chip_cost')` (None ok).
  - Draft: `'switch': switch` in the dict.
- [ ] **Step 4: Run** the class, then `manage.py test product` → all PASS (existing DEVICE-MIXED tests unchanged).
- [ ] **Step 5: Commit** `feat(switch-group): switch sheets go to NETWORK-SWITCH-MIXED on the anchor pallet`

### Task 3: Frontend types, Edit SO toggle, review screen

**Files:**
- Modify: `frontend/interface/IDatatable.ts` (SO type ~15–25)
- Modify: `frontend/app/(main)/sos/[id]/page.tsx` — `EditSOModal` (~1863–1905) **skip-worktree**
- Modify: `frontend/app/ui/pallet/ChecklistScanReview.tsx` (~331–440)

**Interfaces — Consumes:** API fields from Task 1, draft `switch` from Task 2. **Produces:** `switch_group: boolean; switch_pallet_ids: number[]; switch_anchor_id: number | null` on the SO type.

- [ ] **Step 1:** Add the three fields to the SO type.
- [ ] **Step 2:** EditSOModal: checkbox "交换机合并清单 / Switch group" (span 2) under Tantalum, saved as `switch_group`; below it, when checked, the order's switch pallets (`material_type` contains "switch", case-insensitive — same rule) as "Group: 05LP… (first, holds the 清單), 05LP…, …", or "No pallet's material type contains 'switch'" in `var(--ink-4)`. A 400 from the server shows its `error` in the toast.
- [ ] **Step 3:** Review screen: when `draft.switch`, the Board types section title reads "交换机组 / Network switch group" and the mixed hint reads "交换机组 · 每种芯片按片计价"; a chip whose `chip_cost` is null shows its note in yellow (`YELLOW` background on the tag).
- [ ] **Step 4: Verify** `cd frontend && npx tsc --noEmit` → no errors.
- [ ] **Step 5: Commit** (stripped-copy procedure for page.tsx) `feat(switch-group): Edit SO toggle and switch review labels`

### Task 4: Pallets table — collapsed switch group

**Files:**
- Modify: `frontend/app/(main)/sos/[id]/page.tsx` — `PalletsTab` (~1476–1700, desktop table and the mobile list above it) **skip-worktree**

**Interfaces — Consumes:** `so.switch_pallet_ids`, `so.switch_anchor_id` (pass into `PalletsTab` as `switchIds: number[]`, `anchorId: number | null`).

- [ ] **Step 1:** When `switchIds.length > 0`: render the group as one row at the position of its first member — Image: anchor's image; Licence No: "Network Switch · N pallets" + anchor's `ChecklistFlag`; Gateload: first–last gateload; weights: sums (— when none); Material Type: "Network Switch"; Pallet Qty: sum; Board Qty: "—"; NG: sum (badge); actions: `PalletScansButton`, box/checklist button and edit for the **anchor**; a chevron toggles `expanded` (default false). Expanded: the member rows render as today, indented (`paddingLeft` on the Licence cell). Board pallets render as today. Total row unchanged. Mobile: same grouping in the card list (one card + "show N pallets").
- [ ] **Step 2: Verify** `npx tsc --noEmit`; then `npm run build && npm run start`, open an order with the flag on (local DB: set it on a test SO with 3 'Network Switch' pallets + 1 PCB1) → one group row, expands, actions open the anchor; an order with the flag off looks unchanged.
- [ ] **Step 3: Commit** (stripped copy) `feat(switch-group): collapse switch pallets into one row`

### Task 5: Export — verify only (no code change expected)

Owner (2026-12-10): NETWORK-SWITCH-MIXED appears in Processing PCB and Board BOM like
DEVICE-MIXED, so its chip total is visible. The existing all-per-piece path already does this.

- [ ] **Step 1: Verify** under `npm run build && npm run start` (file-saver static import rule): export the local test SO → Activity Based has a "Board part Number: NETWORK-SWITCH-MIXED" block with one "Per piece" row per switch chip at its `chip_cost`; Processing PCB has a NETWORK-SWITCH-MIXED row (Part Qty 0, Chip Total = the switch lines' sum); Board BOM lists its parts with "NA"; export S05-000657 → figures identical to `asset/excel format requirement/S05-000657-2026-12-09.xlsx` (compare with the scratchpad `ev.py`/`chk2.py`).
- [ ] **Step 2:** Only if a check fails: fix in the export code (stripped-copy commit) and re-verify.

### Task 6: MPN page price warning, docs, deploy

**Files:**
- Modify: `frontend/app/(main)/mpns/[id]/page.tsx:308` (per-piece chip with no price)
- Modify: `CLAUDE.md` (Data Model: switch group paragraph; Checklist photo scans: switch path), `.claude/rules/api.md` (SO `switch_group`)
- Modify: spec status → "implemented"

- [ ] **Step 1:** MPN page: a `variable_qty` chip with `chip_cost == null` renders "— no price" on a yellow background (`#fff4d6`).
- [ ] **Step 2:** Docs as listed (short; point to the spec).
- [ ] **Step 3: Verify** full backend suite PASS, `npx tsc --noEmit`, `npm run build`.
- [ ] **Step 4: Commit** `docs(switch-group): CLAUDE.md, api rules; MPN page price warning`
- [ ] **Step 5:** Push + `deploy.sh`; it will exit 2 for migration 0061 → show the owner the migration (adds `so.switch_group`, creates MPN NETWORK-SWITCH-MIXED; no data rewritten) and run `--migrate` only after they confirm.
