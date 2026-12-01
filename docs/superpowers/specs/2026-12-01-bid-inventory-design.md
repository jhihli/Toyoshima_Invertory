# Bids and chip stock (Bids / 库存)

Date: 2026-12-01. Status: implemented.

## Problem

MSFT sells harvested chips in monthly bids. Paul e-mails the list of chips sold
("Chips sold in November bid": MPN, description, manufacturer, item group, line number,
quantity). Each bid sells **part** of what we hold — the rest is sold in later bids — so we
must know what is still for sale and take a bid's chips out of stock.

Owner decisions (2026-12-01):

1. Bids are partial; unsold chips stay for the next bid.
2. Stock is reduced **as soon as the bid is confirmed** — no waiting for the PO.
3. A container (one checklist line / tray) may be split: take 300 of 335, 35 stay.
4. Our part numbers are not renamed to the buyer's spelling (matching handles it).
5. Input is a **screenshot** of Paul's table, read by the office image-analyzer, like
   上传清单.
6. A line short of stock **blocks** confirm.
7. The per-SO MSFT export is unchanged (it is the processing record). Remaining stock is a
   separate export from the inventory tab, in Bid_Template_Chip format.
8. New sidebar page "Bids / 库存" (admin / manager).

## Stock

Nothing stored. A *container* is a `Checklist` line naming a chip, not NG, qty > 0. Its
available qty = `qty − Σ BidAllocation.qty`. Parts are grouped on `fuzzy_key(chip.chip_mpn)`
(the same part sits under several boards as separate Chip rows; I/1 S/5 O/0 fold, so
`EP4CE1SF23C9LN` = `EP4CE15F23C9LN`). FIFO order: SO inbound date, SO, pallet seq, line.

Guards: a checklist line with allocations cannot go below the allocated qty, be marked NG,
change part, or be deleted (also blocks pallet / SO delete, PROTECT) — enforced in
`Checklist.save()` (`SoldStockError`) for every writer (UI edit, photo-scan apply).

## Models (migration 0059)

- `Bid` — name, bid_date, buyer, po_number, note, image, status
  `processing → ready | failed → reserved → shipped` (+ `discarded`), transcription,
  draft, attempts, reserved_at, shipped_date.
- `BidLine` — written on confirm: buyer text, line number, qty, matched `part_key` / `part`.
- `BidAllocation` — (line, checklist, qty). Release deletes the lines (cascade).
- `BidPartAlias` — buyer spelling → our part, learned when the owner picks a match by hand.

## Reading the screenshot

`product/bid_reader.py` and the agent's profile `bid-table` (image-analyzer
`src/analyzer/profiles.py`, same crops and prompt — change both). The e-mail has no fixed
layout and an 8B model drops rows of a long table, so the image is cut into horizontal
strips (height 0.30 × width, 25 % overlap), each read as plain lines
`LINE | MPN | QTY | MANUFACTURER | ITEM GROUP` plus `TOTAL | n`, merged on Line Number;
disagreeing strips are kept as a `conflict`. Task id `bid-scan-<id>-a<n>`; the result comes
back through the existing `checklist-scans/analyzer-callback/` (dispatch on the prefix).

Eval on Paul's 2026-12-01 e-mail (qwen3-vl:8b): 12/12 lines and TOTAL exact, one strip
misread `THGBMFG6C1LBAIL` → flagged, near-matched to the right part. 14 s full-page
screenshot, 8 s cropped table.

Checks shown on review (errors block confirm): Σ lines = TOTAL, duplicate line numbers,
unmatched part, short of stock, allocation ≠ qty; warnings for skipped line numbers.

## Flow

Upload (button, drag-drop or Ctrl+V) → reading → review: edit lines, pick parts (closest
suggestions first), expand a line to change which containers it takes from → **Confirm**
(one transaction, row locks, allocations re-validated; 409 if another bid took the same
stock) → reserved: pick list (on screen grouped by pallet, and Excel), **Release** back to
review, or **Shipped** (pick-up date, buyer, PO) which is final.

## Follow-up (2026-12-01, owner review)

- Stock counts **MSFT orders only** (`bids.STOCK_VENDOR`).
- Line Number is no longer shown, edited or checked (still used to merge strips).
- Match badges explain themselves on hover (`bids.explain`, Chinese text).
- Bid summary Excel (汇总表 / Summary, on the bid page once confirmed): every part before / removed
  / after, plus a By SO sheet. Built from `Bid.snapshot`, frozen at confirm (later bids don't change
  it; release clears it).
- Processing log per bid (`Bid.log`, migration 0060): every step and every network / server error,
  plus who confirmed / released / shipped.

## Choosing containers (2026-12-01)

Per line: **优先从 SO** (`prefer_so`: that order first, then FIFO) and **pins** (a number typed
in Take = exactly that many from that container, 0 = skip it, empty = let the system decide).
Whatever the pins leave short is filled automatically, so the line always adds up. Confirm takes
the shown allocations as-is (pins, no auto-fill) and re-validates them.

## API

See `.claude/rules/api.md` (Bids section).
