---
description: API endpoints reference and error handling for TGT Inventory
---
## Account (`/account/`)
| Method | Path | Purpose |
|--------|------|---------|
| GET/POST | `users/` | List users or authenticate |
| GET | `user-info/` | Current user info |
| POST | `register/` | Create new user |

## Sales orders (`/product/`)
| Method | Path | Purpose |
|--------|------|---------|
| GET/PUT/DELETE | `sos/<id>/` | SO detail / edit. `switch_group` (bool) is writable — 400 `{"error"}` when switch lines sit on several pallets; `switch_pallet_ids`, `switch_anchor_id` read-only. Pallet PUT/DELETE also 400 when it would move the switch group's first pallet while it holds lines |

## Checklist photo scans (`/product/`, JWT, admin/manager only)
| Method | Path | Purpose |
|--------|------|---------|
| GET/POST | `sos/<id>/checklist-scans/` | List (`?pallet=`) / upload photos (multipart `images`) |
| GET | `checklist-scans/<id>/` | Scan + draft + transcription |
| POST | `checklist-scans/<id>/preview/` | `{draft}` → `{check}` (dry run, writes nothing) |
| POST | `checklist-scans/<id>/rebuild/` | `{pallet_id?, overrides?}` → re-derived draft (no model call) |
| POST | `checklist-scans/<id>/confirm/` | `{draft}` → applied in one transaction; 409 = stale draft |
| POST | `checklist-scans/<id>/discard/`, `retry/` | Discard / read again |
| POST | `checklist-scans/<id>/undo/` | Take a confirm back (journal-reversed, back to ready); 409 = edited since, 400 = confirmed before undo existed |
| POST | `checklist-scans/analyzer-callback/` | Office image-analyzer result — **no JWT**, `X-IA-Signature` HMAC over `"<X-IA-Timestamp>." + body`, ≤5 min old |

## Bids and chip stock (`/product/`, JWT, admin/manager only)
| Method | Path | Purpose |
|--------|------|---------|
| GET/POST | `bids/` | List (`?status=`) / create: multipart `image` (screenshot, read async) or JSON `{name?}` (by hand) |
| GET/PATCH | `bids/<id>/` | Bid + draft + check + containers / edit `name, bid_date, buyer, po_number, note` |
| POST | `bids/<id>/draft/` | `{draft}` → re-matched, re-allocated, saved (ready/failed only) |
| POST | `bids/<id>/confirm/` | `{draft}` → reserved, stock taken; 409 = stock changed, re-allocate |
| POST | `bids/<id>/unreserve/`, `ship/` | Release back to review / `{shipped_date, buyer?, po_number?}` final |
| POST | `bids/<id>/discard/`, `retry/` | Discard / read the screenshot again |
| GET | `bids/<id>/pick-list/` | Containers to pick, floor order |
| GET | `bids/inventory/` | Stock per part (`?part=<key>` → its containers) |
| GET | `bids/ledger/` | Stock ledger: per part / SO harvested, each reserved/shipped bid's take, available now |

## Error Handling
- Validate with `serializer.is_valid()` → return `serializer.errors` + `HTTP 400`
- Missing record → `HTTP 404` + `{ "error": "X not found" }`
- Scanner: wrap in try/except → `{ "success": false, "error": str(e) }`
- Scanner success: `{ "success": true, "data": {...} }`
- Delete success: `HTTP 204` empty body
