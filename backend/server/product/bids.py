"""Bid chip stock: what is left to sell, and taking a bid's chips out of it.

Stock is never stored. A checklist container (a `Checklist` line naming a chip, not NG,
qty > 0) holds `qty` chips; its available qty is `qty` minus its BidAllocations (reserved and
shipped bids — unreserving deletes them). Parts are grouped on `scan_match.fuzzy_key` of the
chip's part number, so the same part under several boards (one Chip row per MPN) is one
stock line, and I/1 S/5 O/0 spellings (EP4CE1SF23C9LN = EP4CE15F23C9LN) meet.

A bid's `draft` is what the review screen edits:

    {"total": 5876 | null,
     "lines": [{"uid", "line_number", "mpn_text", "qty", "manufacturer", "item_group",
                "description", "conflict", "part_key", "part", "match", "suggestions",
                "prefer_so": "" | so_number, "pins": [{"checklist_id", "qty"}],
                "alloc_mode": "auto" | "manual", "allocations": [{"checklist_id", "qty"}]}]}

Allocation: `pins` are the owner's own choices — a container with a number is taken exactly
that many (0 = never take from it). Whatever the pins leave short is filled automatically,
first from `prefer_so` (if set), then first-in-first-out. `allocations` is always derived;
`alloc_mode` is "manual" when the line has pins.

`normalize()` is the single place a draft is (re)derived: matching, FIFO allocation for
`auto` lines, clipping of manual ones. `confirm()` is the single writer; it re-validates
everything under row locks. Nothing here is a model call.
"""
from collections import Counter, OrderedDict
from difflib import SequenceMatcher
import uuid

from django.db import transaction
from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import Bid, BidAllocation, BidLine, BidPartAlias, Checklist
from .scan_match import fuzzy_key, same_part

STOCK_VENDOR = 'MSFT'     # only MSFT harvested chips are sold in bids
NEAR_MIN = 0.85          # similarity for a pre-selected (yellow) near match
SUGGEST_MIN = 0.5


class BidError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ─────────────────────────────────────────────────────────── stock

def _stock_qs():
    return (Checklist.objects
            .filter(chip__isnull=False, is_ng=False, qty__gt=0,
                    pallet__so__vendor__name__iexact=STOCK_VENDOR)
            .select_related('chip__brand', 'pallet__so')
            .annotate(sold=Coalesce(Sum('bid_allocations__qty'), 0),
                      shipped=Coalesce(Sum('bid_allocations__qty',
                                           filter=Q(bid_allocations__line__bid__status='shipped')), 0))
            # First in, first out: oldest order first, then pallet and line order.
            .order_by('pallet__so__inbound_date', 'pallet__so_id', 'pallet__pallet_seq', 'id'))


def _container(c):
    p = c.pallet
    return {'checklist_id': c.id, 'barcode': c.barcode, 'so_id': p.so_id, 'so_number': p.so.so_number,
            'pallet_id': p.id, 'pallet_seq': p.pallet_seq,
            'pallet_label': p.licence_number or f'Pallet #{p.pallet_seq}',
            'qty': c.qty, 'sold': c.sold, 'shipped': c.shipped, 'available': max(0, c.qty - c.sold)}


def stock():
    """OrderedDict part_key → {part info, containers (FIFO order)}."""
    parts = OrderedDict()
    names = {}
    for c in _stock_qs():
        k = fuzzy_key(c.chip.chip_mpn)
        if not k:
            continue
        p = parts.get(k)
        if p is None:
            p = parts[k] = {'key': k, 'part': '', 'manufacturer': '', 'item_group': '', 'description': '',
                            'chip_type': '', 'containers': []}
            names[k] = Counter()
        names[k][c.chip.chip_mpn.strip()] += 1
        for f, v in (('manufacturer', c.chip.brand.name if c.chip.brand_id else ''),
                     ('item_group', c.chip.item_group), ('description', c.chip.description),
                     ('chip_type', c.chip.chip_type)):
            if not p[f] and v:
                p[f] = v
        p['containers'].append(_container(c))
    for k, p in parts.items():
        p['part'] = names[k].most_common(1)[0][0]
    return parts


def summary(parts=None):
    """One row per part: harvested / reserved / shipped / available, and per SO."""
    parts = stock() if parts is None else parts
    rows = []
    for p in parts.values():
        cs = p['containers']
        by_so = OrderedDict()
        for c in cs:
            s = by_so.setdefault(c['so_id'], {'so_id': c['so_id'], 'so_number': c['so_number'],
                                              'harvested': 0, 'reserved': 0, 'shipped': 0,
                                              'available': 0, 'containers': 0})
            s['harvested'] += c['qty']
            s['reserved'] += c['sold'] - c['shipped']
            s['shipped'] += c['shipped']
            s['available'] += c['available']
            s['containers'] += 1
        harvested = sum(c['qty'] for c in cs)
        sold = sum(c['sold'] for c in cs)
        shipped = sum(c['shipped'] for c in cs)
        rows.append({k: p[k] for k in ('key', 'part', 'manufacturer', 'item_group', 'description', 'chip_type')}
                    | {'harvested': harvested, 'reserved': sold - shipped, 'shipped': shipped,
                       'available': sum(c['available'] for c in cs), 'containers': len(cs),
                       'sos': list(by_so.values())})
    rows.sort(key=lambda r: r['part'].upper())
    return rows


# ─────────────────────────────────────────────────────────── matching

def resolve(text, parts, aliases=None):
    """The buyer's part text → (part_key | None, match, suggestions).
    match: exact | alias | prefix | near | none. Only exact/alias are certain."""
    k = fuzzy_key(text)
    sugg = sorted(((SequenceMatcher(None, k, pk).ratio(), pk) for pk in parts), reverse=True)
    suggestions = [{'key': pk, 'part': parts[pk]['part']} for r, pk in sugg[:5] if r >= SUGGEST_MIN]
    if not k:
        return None, 'none', suggestions
    aliases = aliases if aliases is not None else {a.text_key: a.part_key for a in BidPartAlias.objects.all()}
    if k in parts:
        return k, 'exact', suggestions
    if aliases.get(k) in parts:
        return aliases[k], 'alias', suggestions
    pref = [pk for pk in parts if same_part(k, pk)]
    if len(pref) == 1:
        return pref[0], 'prefix', suggestions
    if sugg and sugg[0][0] >= NEAR_MIN and (len(sugg) == 1 or sugg[1][0] < sugg[0][0]):
        return sugg[0][1], 'near', suggestions
    return None, 'none', suggestions


def _diff(a, b):
    """Human description of how b differs from a, character by character (Chinese UI text)."""
    out = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b).get_opcodes():
        if op == 'replace':
            out.append(f'“{a[i1:i2]}” ↔ “{b[j1:j2]}”')
        elif op == 'delete':
            out.append(f'Paul 多了 “{a[i1:i2]}”')
        elif op == 'insert':
            out.append(f'Paul 少了 “{b[j1:j2]}”')
    return '，'.join(out)


def explain(buyer, ours, match):
    """Why a line matched the way it did — shown when the owner hovers the match badge."""
    if not ours:
        return '库存里没有相近的料号，请在下拉选单里选，或删除这一行。'
    if match == 'owner':
        return f'你手动选了 {ours}。确认后系统会记住：以后 “{buyer}” 自动对到 {ours}。'
    if match == 'alias':
        return f'之前确认过：“{buyer}” 就是我们的 {ours}。'
    b, o = (buyer or '').upper().strip(), ours.upper().strip()
    if b == o:
        return ''
    if match == 'exact':
        return (f'写法略有不同（{_diff(b, o)}），但只差 S/5、I/1、O/0 这类易混字符，'
                f'视为同一颗：{ours}。')
    if match == 'prefix':
        if b.startswith(o):
            return (f'Paul 写的 {buyer} 比我们的 {ours} 多了后缀 “{buyer[len(ours):]}”，前面完全一样。'
                    '后缀通常是等级/封装代码，同一颗芯片就直接确认；不是的话请改选。')
        if o.startswith(b):
            return (f'我们的 {ours} 比 Paul 写的 {buyer} 多了后缀 “{ours[len(buyer):]}”，前面完全一样。'
                    '同一颗芯片就直接确认；不是的话请改选。')
        return f'前缀相同：Paul 写 {buyer}，我们是 {ours}。请确认是同一颗。'
    if match == 'near':
        return (f'不完全一样：Paul 写 {buyer}，我们是 {ours}（{_diff(b, o)}）。'
                '多半是截图读错了一两个字，请对照截图确认；不是同一颗就改选。')
    return ''


# ─────────────────────────────────────────────────────────── draft

def _int(v):
    try:
        return int(str(v).replace(',', '').strip())
    except (TypeError, ValueError):
        return None


def from_transcription(tr):
    """The reader's transcription → an un-normalized draft. A row read two ways keeps both
    spellings in `conflict`; normalize() prefers the one that matches a part."""
    conflicts = {}
    for c in (tr or {}).get('conflicts') or []:
        conflicts.setdefault((c.get('line_number'), c.get('field')), c.get('values') or [])
    lines = []
    for r in (tr or {}).get('lines') or []:
        mpn_alts = conflicts.get((r.get('line_number'), 'mpn')) or []
        qty_alts = conflicts.get((r.get('line_number'), 'qty')) or []
        note = []
        if mpn_alts:
            note.append('part read as ' + ' / '.join(str(v) for v in mpn_alts))
        if qty_alts:
            note.append('qty read as ' + ' / '.join(str(v) for v in qty_alts))
        lines.append({'line_number': r.get('line_number'), 'mpn_text': r.get('mpn') or '',
                      'qty': r.get('qty'), 'manufacturer': r.get('manufacturer') or '',
                      'item_group': r.get('item_group') or '', 'description': r.get('description') or '',
                      'conflict': '; '.join(note), 'mpn_alternatives': [str(v) for v in mpn_alts],
                      'match': '', 'alloc_mode': 'auto', 'allocations': []})
    return {'total': (tr or {}).get('total'), 'lines': lines}


def normalize(draft, parts=None):
    """Re-derive a draft: match parts (unless the owner picked one), FIFO-allocate `auto`
    lines, clip `manual` ones to what is there. Returns a new draft dict."""
    parts = stock() if parts is None else parts
    aliases = {a.text_key: a.part_key for a in BidPartAlias.objects.all()}
    src = draft if isinstance(draft, dict) else {}
    lines = []
    for raw in src.get('lines') or []:
        if not isinstance(raw, dict):
            continue
        l = {'uid': str(raw.get('uid') or uuid.uuid4().hex[:10]),
             'line_number': _int(raw.get('line_number')),
             'mpn_text': ' '.join(str(raw.get('mpn_text') or '').split())[:200],
             'qty': _int(raw.get('qty')),
             'manufacturer': str(raw.get('manufacturer') or '')[:100],
             'item_group': str(raw.get('item_group') or '')[:100],
             'description': str(raw.get('description') or '')[:500],
             'conflict': str(raw.get('conflict') or ''),
             'mpn_alternatives': [str(v) for v in raw.get('mpn_alternatives') or []],
             'prefer_so': str(raw.get('prefer_so') or '')[:100],
             'pins': _pins(raw),
             'autofill': raw.get('autofill', True) is not False}
        if raw.get('match') == 'owner' and raw.get('part_key') in parts:
            l['part_key'], l['match'] = raw['part_key'], 'owner'
            _, _, l['suggestions'] = resolve(l['mpn_text'], parts, aliases)
        else:
            best = None
            for text in [l['mpn_text']] + l['mpn_alternatives']:
                r = resolve(text, parts, aliases)
                if best is None or (r[1] in ('exact', 'alias') and best[1] not in ('exact', 'alias')):
                    best = r
            l['part_key'], l['match'], l['suggestions'] = best
        l['part'] = parts[l['part_key']]['part'] if l['part_key'] else ''
        l['match_note'] = explain(l['mpn_text'], l['part'], l['match'])
        lines.append(l)

    # Every line's pins first (clipped to what is there), then the auto-fill of what is short.
    used = Counter()
    for l in lines:
        conts = parts.get(l['part_key'], {}).get('containers', []) if l['part_key'] else []
        avail = {c['checklist_id']: c['available'] for c in conts}
        pins, l['allocations'] = [], []
        for cid, q in l['pins']:
            if cid not in avail:
                continue                               # part changed, or container gone
            q = max(0, min(q, avail[cid] - used[cid]))
            pins.append({'checklist_id': cid, 'qty': q})
            if q:
                l['allocations'].append({'checklist_id': cid, 'qty': q})
                used[cid] += q
        l['pins'] = pins
    for l in lines:
        autofill = l.pop('autofill')
        need = (l['qty'] or 0) - sum(a['qty'] for a in l['allocations'])
        if not autofill or not l['part_key'] or need <= 0:
            continue
        fixed = {p['checklist_id'] for p in l['pins']}
        conts = parts.get(l['part_key'], {}).get('containers', [])
        if l['prefer_so']:
            conts = sorted(conts, key=lambda c: c['so_number'] != l['prefer_so'])   # stable: FIFO within
        for c in conts:
            if need <= 0:
                break
            if c['checklist_id'] in fixed:
                continue
            take = min(need, c['available'] - used[c['checklist_id']])
            if take > 0:
                l['allocations'].append({'checklist_id': c['checklist_id'], 'qty': take})
                used[c['checklist_id']] += take
                need -= take
    for l in lines:
        l['alloc_mode'] = 'manual' if l['pins'] else 'auto'
    return {'total': _int(src.get('total')), 'lines': lines}


def _pins(raw):
    """[(checklist_id, qty)] from a draft line. Drafts from before pins existed carried a
    manual line's choices in `allocations`."""
    src = raw.get('pins')
    if not isinstance(src, list):
        src = raw.get('allocations') if raw.get('alloc_mode') == 'manual' else []
    out, seen = [], set()
    for a in src if isinstance(src, list) else []:
        cid, q = _int((a or {}).get('checklist_id')), _int((a or {}).get('qty'))
        if cid is None or q is None or q < 0 or cid in seen:
            continue
        seen.add(cid)
        out.append((cid, q))
    return out


def check(draft, parts=None):
    """Issues of a normalized draft: {'errors': [...], 'warnings': [...], 'lines': {uid: {...}}, 'sum'}.
    Any error blocks confirm."""
    parts = stock() if parts is None else parts
    errors, warnings, per = [], [], {}
    lines = draft.get('lines') or []
    if not lines:
        errors.append('No lines yet.')
    total_qty = sum(l['qty'] or 0 for l in lines)
    if draft.get('total') is not None and total_qty != draft['total']:
        errors.append(f'Lines add up to {total_qty:,}, but the TOTAL is {draft["total"]:,}. '
                      'Fix the line that was misread (or the total).')
    keys = Counter(l['part_key'] for l in lines if l['part_key'])
    for l in lines:
        e = []
        p = parts.get(l['part_key']) if l['part_key'] else None
        in_stock = sum(c['available'] for c in p['containers']) if p else 0
        allocated = sum(a['qty'] for a in l['allocations'])
        if not l['mpn_text']:
            e.append('Part number is empty.')
        if not l['qty'] or l['qty'] <= 0:
            e.append('Quantity must be more than 0.')
        if p is None:
            e.append('Pick which of our parts this is.')
        elif in_stock < (l['qty'] or 0) and keys[l['part_key']] == 1:
            e.append(f'Only {in_stock:,} in stock.')
        elif l['qty'] and allocated != l['qty']:
            e.append(f'{allocated:,} of {l["qty"]:,} taken from containers.')
        if keys.get(l['part_key'], 0) > 1:
            e.append('Another line is the same part — merge them.')
        per[l['uid']] = {'errors': e, 'in_stock': in_stock, 'allocated': allocated,
                         'yellow': l['match'] in ('prefix', 'near') or bool(l['conflict'])}
        errors += [f'{l["mpn_text"] or "(empty line)"}: {m}' for m in e]
    return {'errors': errors, 'warnings': warnings, 'lines': per, 'sum': total_qty}


def containers_for(draft, parts):
    """part_key → containers, for the parts a draft uses (the allocation editor's choices)."""
    keys = {l['part_key'] for l in draft.get('lines') or [] if l.get('part_key')}
    return {k: parts[k]['containers'] for k in keys if k in parts}


# ─────────────────────────────────────────────────────────── writers

@transaction.atomic
def confirm(bid, draft):
    """Write the bid's lines and allocations (stock leaves at once). The draft's allocations
    are taken as given — not re-run FIFO — and re-validated under row locks."""
    if bid.status != 'ready':
        raise BidError(f'This bid is {bid.get_status_display().lower()}; only a bid under review can be confirmed.')
    if not isinstance(draft, dict):
        raise BidError('draft must be an object')
    # Take the allocations exactly as shown: pin each, no auto-fill.
    frozen = {**draft, 'lines': [{**l, 'pins': l.get('allocations') or [], 'autofill': False}
                                 for l in draft.get('lines') or [] if isinstance(l, dict)]}
    ids = {_int(a.get('checklist_id')) for l in frozen['lines'] for a in l.get('allocations') or []
           if isinstance(a, dict)}
    list(Checklist.objects.select_for_update().filter(pk__in=ids).values_list('id', flat=True))
    parts = stock()
    norm = normalize(frozen, parts)
    # normalize() only drops or clips an allocation that is no longer possible.
    for before, after in zip(frozen['lines'], norm['lines']):
        given = sum(_int(a.get('qty')) or 0 for a in before.get('allocations') or [] if isinstance(a, dict))
        if given != sum(a['qty'] for a in after['allocations']):
            raise BidError('Stock changed since this draft was made (another bid took some of the same '
                           'containers). Re-allocate and confirm again.', 409)
    issues = check(norm, parts)
    if issues['errors']:
        raise BidError(issues['errors'][0])
    written = 0
    for l in norm['lines']:
        line = BidLine.objects.create(
            bid=bid, line_number=l['line_number'], mpn_text=l['mpn_text'], description=l['description'],
            manufacturer=l['manufacturer'], item_group=l['item_group'], qty=l['qty'],
            part_key=l['part_key'], part=l['part'])
        BidAllocation.objects.bulk_create(
            [BidAllocation(line=line, checklist_id=a['checklist_id'], qty=a['qty']) for a in l['allocations']])
        written += len(l['allocations'])
        if l['match'] == 'owner':
            k = fuzzy_key(l['mpn_text'])
            if k and k != l['part_key']:
                BidPartAlias.objects.update_or_create(
                    text_key=k, defaults={'text': l['mpn_text'], 'part_key': l['part_key'], 'part': l['part']})
    bid.draft = norm
    bid.status, bid.reserved_at, bid.error = 'reserved', timezone.now(), ''
    bid.snapshot = snapshot(parts, norm, bid.reserved_at, bid_id=bid.id)
    bid.save(update_fields=['draft', 'status', 'reserved_at', 'error', 'snapshot', 'updated_at'])
    return {'lines': len(norm['lines']), 'containers': written, 'qty': issues['sum']}


def _removed_by_bid(exclude_bid_id=None):
    """What each reserved / shipped bid took: ({checklist_id: Counter({bid_id: qty})}, [bid, ...]
    oldest confirm first)."""
    per = {}
    qs = (BidAllocation.objects.filter(line__bid__status__in=('reserved', 'shipped'))
          .values('checklist_id', 'line__bid_id').annotate(q=Sum('qty')))
    if exclude_bid_id:
        qs = qs.exclude(line__bid_id=exclude_bid_id)
    for r in qs:
        per.setdefault(r['checklist_id'], Counter())[r['line__bid_id']] += r['q']
    ids = {b for c in per.values() for b in c}
    order = {}                                  # bid id → its part keys in Bid lines order
    for bid_id, key in BidLine.objects.filter(bid_id__in=ids).order_by('bid_id', 'id').values_list('bid_id', 'part_key'):
        if key not in order.setdefault(bid_id, []):
            order[bid_id].append(key)
    hist = [{'id': b.id, 'name': b.name or f'Bid {b.id}', 'status': b.status,
             'reserved_at': b.reserved_at.isoformat() if b.reserved_at else None,
             'shipped_date': b.shipped_date.isoformat() if b.shipped_date else None,
             'parts': order.get(b.id, [])}
            for b in Bid.objects.filter(pk__in=ids).order_by('reserved_at', 'id')]
    return per, hist


def snapshot(parts, draft, at, bid_id=None):
    """Stock of EVERY part (and per SO) just before and just after this bid, frozen at confirm
    time so the bid's summary never changes when later bids take more. `parts` is the stock
    read before the allocations were written. Also frozen: what each EARLIER bid took
    (`history`, and `earlier` per part / SO), so the summary can show the whole ledger up to
    this bid — harvested = before + everything earlier bids took."""
    taken = Counter()
    for l in draft['lines']:
        for a in l['allocations']:
            taken[a['checklist_id']] += a['qty']
    earlier_by_cont, history = _removed_by_bid(exclude_bid_id=bid_id)
    rows = []
    for p in parts.values():
        by_so = OrderedDict()
        for c in p['containers']:
            s = by_so.setdefault(c['so_number'], {'so_number': c['so_number'], 'before': 0, 'removed': 0,
                                                  'earlier': Counter()})
            s['before'] += c['available']
            s['removed'] += taken.get(c['checklist_id'], 0)
            s['earlier'].update(earlier_by_cont.get(c['checklist_id'], {}))
        sos = []
        for s in by_so.values():
            earlier = {str(k): v for k, v in s['earlier'].items() if v}
            if s['before'] or s['removed'] or earlier:
                sos.append({'so_number': s['so_number'], 'before': s['before'], 'removed': s['removed'],
                            'after': s['before'] - s['removed'], 'earlier': earlier,
                            'harvested': s['before'] + sum(earlier.values())})
        before = sum(s['before'] for s in sos)
        removed = sum(s['removed'] for s in sos)
        earlier = Counter()
        for s in sos:
            earlier.update(s['earlier'])
        rows.append({'key': p['key'], 'part': p['part'], 'manufacturer': p['manufacturer'],
                     'item_group': p['item_group'], 'description': p['description'],
                     'before': before, 'removed': removed, 'after': before - removed, 'sos': sos,
                     'earlier': dict(earlier), 'harvested': before + sum(earlier.values())})
    rows.sort(key=lambda r: r['part'].upper())
    return {'at': at.isoformat(), 'parts': rows, 'history': history,
            'before': sum(r['before'] for r in rows), 'removed': sum(r['removed'] for r in rows),
            'after': sum(r['after'] for r in rows), 'harvested': sum(r['harvested'] for r in rows)}


def ledger():
    """Live stock ledger over ALL reserved / shipped bids: per part (and per SO) harvested, what
    each bid took, and what is available now. harvested − Σ bids = available."""
    parts = stock()
    per, history = _removed_by_bid()
    rows = []
    for p in parts.values():
        by_so = OrderedDict()
        for c in p['containers']:
            s = by_so.setdefault(c['so_number'], {'so_number': c['so_number'], 'harvested': 0,
                                                  'available': 0, 'removed': Counter()})
            s['harvested'] += c['qty']
            s['available'] += c['available']
            s['removed'].update(per.get(c['checklist_id'], {}))
        sos = [{**s, 'removed': {str(k): v for k, v in s['removed'].items() if v}} for s in by_so.values()]
        removed = Counter()
        for s in sos:
            removed.update(s['removed'])
        rows.append({'key': p['key'], 'part': p['part'], 'manufacturer': p['manufacturer'],
                     'item_group': p['item_group'], 'harvested': sum(s['harvested'] for s in sos),
                     'available': sum(s['available'] for s in sos), 'removed': dict(removed), 'sos': sos})
    rows.sort(key=lambda r: r['part'].upper())
    return {'bids': history, 'parts': rows}


@transaction.atomic
def unreserve(bid):
    """Give a reserved bid's chips back to stock; the bid returns to review with its draft."""
    if bid.status != 'reserved':
        raise BidError('Only a reserved (not yet shipped) bid can be released.')
    bid.lines.all().delete()                   # cascades to the allocations
    bid.status, bid.reserved_at, bid.snapshot = 'ready', None, None
    bid.save(update_fields=['status', 'reserved_at', 'snapshot', 'updated_at'])


def ship(bid, shipped_date, buyer=None, po_number=None):
    if bid.status != 'reserved':
        raise BidError('Only a reserved bid can be marked shipped.')
    if not shipped_date:
        raise BidError('Pick-up date is required.')
    bid.shipped_date = shipped_date
    if buyer is not None:
        bid.buyer = buyer[:200]
    if po_number is not None:
        bid.po_number = po_number[:100]
    bid.status = 'shipped'
    bid.save(update_fields=['shipped_date', 'buyer', 'po_number', 'status', 'updated_at'])


def pick_list(bid):
    """Rows for the pick list of a reserved / shipped bid, in floor order (SO → pallet → line)."""
    rows = []
    allocs = (BidAllocation.objects.filter(line__bid=bid)
              .select_related('line', 'checklist__pallet__so')
              .annotate(total_sold=Coalesce(Sum('checklist__bid_allocations__qty'), 0)))
    for a in allocs:
        c, p = a.checklist, a.checklist.pallet
        rows.append({'line_number': a.line.line_number, 'mpn_text': a.line.mpn_text, 'part': a.line.part,
                     'so_number': p.so.so_number, 'pallet_seq': p.pallet_seq,
                     'pallet_label': p.licence_number or f'Pallet #{p.pallet_seq}',
                     'barcode': c.barcode, 'container_qty': c.qty, 'take': a.qty,
                     'left': max(0, c.qty - a.total_sold),
                     '_order': (p.so.inbound_date, p.so_id, p.pallet_seq, c.id)})
    rows.sort(key=lambda r: r.pop('_order'))
    return rows


def _sheet_lines(lines, conts, so_before, total_before):
    """Shared by draft_sheet / bid_sheet. conts: checklist_id → (so_number, pallet_seq, pallet_label)."""
    out = []
    for l in lines:
        groups = OrderedDict()
        for a in l.get('allocations') or []:
            c = conts.get(a['checklist_id'])
            if c is None:
                continue
            so, seq, label = c
            g = groups.setdefault(so, {'so_number': so, 'pallets': {}, 'take': 0})
            g['pallets'][seq] = label
            g['take'] += a['qty']
        key = l.get('part_key')
        gs = []
        for g in groups.values():
            before = so_before.get((key, g['so_number']))
            gs.append({'so_number': g['so_number'], 'take': g['take'],
                       'pallets': [{'seq': s, 'label': g['pallets'][s]} for s in sorted(g['pallets'])],
                       'so_before': before, 'so_after': None if before is None else before - g['take']})
        take = sum(g['take'] for g in gs)
        tb = total_before.get(key)
        out.append({'mpn_text': l.get('mpn_text', ''), 'manufacturer': l.get('manufacturer', ''),
                    'part': l.get('part', ''), 'qty': l.get('qty'), 'take': take,
                    'yellow': l.get('match') in ('prefix', 'near') or bool(l.get('conflict')),
                    'groups': gs, 'total_before': tb, 'total_after': None if tb is None else tb - take})
    return out


def draft_sheet(draft, parts):
    """Per buyer line: which SO (and pallets) the current draft takes it from, with that SO's and
    the whole part's stock before / after — page 1 of the draft pick list. Nothing reserved."""
    conts, so_before, total_before = {}, Counter(), Counter()
    for p in parts.values():
        for c in p['containers']:
            conts[c['checklist_id']] = (c['so_number'], c['pallet_seq'], c['pallet_label'])
            so_before[(p['key'], c['so_number'])] += c['available']
            total_before[p['key']] += c['available']
    return _sheet_lines(draft.get('lines') or [], conts, so_before, total_before)


def bid_sheet(bid):
    """The same for a reserved / shipped bid: allocations as confirmed, before / after from the
    snapshot frozen at confirm (so it never changes when later bids take more)."""
    lines = (bid.draft or {}).get('lines') or []
    ids = {a['checklist_id'] for l in lines for a in l.get('allocations') or []}
    conts = {c.id: (c.pallet.so.so_number, c.pallet.pallet_seq,
                    c.pallet.licence_number or f'Pallet #{c.pallet.pallet_seq}')
             for c in Checklist.objects.filter(pk__in=ids).select_related('pallet__so')}
    so_before, total_before = {}, {}
    for p in (bid.snapshot or {}).get('parts') or []:
        total_before[p['key']] = p['before']
        for s in p.get('sos') or []:
            so_before[(p['key'], s['so_number'])] = s['before']
    return _sheet_lines(lines, conts, so_before, total_before)


def draft_pick_list(draft):
    """The same rows for a bid still under review, from its draft allocations — for preparing
    the chips before the PO arrives. Nothing is reserved: `left` is what would stay if it were
    confirmed now."""
    takes = [(l, a) for l in draft.get('lines') or [] for a in l.get('allocations') or []]
    if not takes:
        return []
    ids = {a['checklist_id'] for _, a in takes}
    conts = {c.id: c for c in (Checklist.objects.filter(pk__in=ids).select_related('pallet__so')
                                .annotate(sold=Coalesce(Sum('bid_allocations__qty'), 0)))}
    taken = Counter()
    for _, a in takes:
        taken[a['checklist_id']] += a['qty']
    rows = []
    for l, a in takes:
        c = conts.get(a['checklist_id'])
        if c is None:
            continue
        p = c.pallet
        rows.append({'line_number': l.get('line_number'), 'mpn_text': l.get('mpn_text', ''), 'part': l.get('part', ''),
                     'so_number': p.so.so_number, 'pallet_seq': p.pallet_seq,
                     'pallet_label': p.licence_number or f'Pallet #{p.pallet_seq}',
                     'barcode': c.barcode, 'container_qty': c.qty, 'take': a['qty'],
                     'left': max(0, c.qty - c.sold - taken[c.id]),
                     '_order': (p.so.inbound_date, p.so_id, p.pallet_seq, c.id)})
    rows.sort(key=lambda r: r.pop('_order'))
    return rows
