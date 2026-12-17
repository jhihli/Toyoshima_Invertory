"""Checklist photo → draft → apply. Deterministic; the model only transcribes.

build_draft(scan)       the model's transcription, matched against the database and the
                        pallet's CURRENT state, as a reviewable plan (plain JSON).
apply_draft(pallet, d)  every write the plan makes, re-validated against the database at
                        apply time, in one transaction. Raises DraftError (nothing written).
preview_check(pallet,d) apply_draft inside a savepoint that is always rolled back, then
                        Pallet.checklist_check() on the would-be state: reconciliation is the
                        existing checker run on the draft, never a second implementation.
learn_from_confirm(d)   owner corrections → ChecklistCorrection.
undo_confirm(p, result) reverses a confirm from the journal apply_draft left in its result,
                        refusing (409) when anything it wrote was changed since.

Owner edits come in two kinds. Choices (tick a chip addition, use the sheet value for a
conflicting row, keep/replace a board count, tick a deletion) are flipped in the draft
itself. Content edits (a part number, a qty, a capacity class, which MPN a header means)
go into `overrides` and the draft is rebuilt, so chip plans and line actions are always
derived by this module; `previous=` carries the choices across a rebuild.

Draft shape (all keys always present):
  pallet_id, pallet_options[{id,label,barcode}], errors[] (red), warnings[] (yellow),
  label{so_number,pallet_barcode,weight_text,weight,stored_weight,weight_mismatch},
  mpns[{key,text,board_qty,current_board_qty,board_qty_choice('sheet'|'keep'),match
        ('exact'|'correction'|'near'|'new'|'dup'|'owner'),mpn_id,new_name,name,suggestions[],
        yellow[],skip,chips[{part,brand,slot_group,item_group,exists,apply,shared,note}],
        unresolved[{text,options[]}],notes[]}],
  missing_pallet_mpns[{mpn_id,name,board_qty}],
  lines[{index,column,brand,part,raw_model,qty,capacity,capacity_source,candidates[],
         yellow[],action('fill'|'same'|'conflict'|'create'|'flag'),row_id,existing,
         use_sheet,flag}],
  delete_rows[{row_id,index,barcode,apply}], extra_rows[{row_id,index,model,qty,reason}],
  capacity_classes[], overrides{}, initial{}, check{}
"""
import re

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from .models import (
    Pallet, MPN, Chip, ChipBrand, PalletMPN, Checklist, PalletChipNG, ChecklistCorrection, SoldStockError,
    SWITCH_MPN_NAME,
)
from .scan_match import (
    norm, fuzzy_key, mpn_key, same_part, similarity, capacity_class, decode_capacity, parse_weight,
)
from .scan_local import header_parts, candidate_score, AUTO_PICK, CANDIDATE_MIN

NEAR_MPN = 0.8          # best MPN similarity at/above which it is pre-selected (yellow)
SUGGEST_MPN = 0.6       # MPN names at/above this are offered as suggestions
SUGGEST_PART = 0.75     # part numbers at/above this are offered as suggestions
WEIGHT_TOLERANCE = 0.5  # lb
_CAPACITY_SHAPED = re.compile(r'^\d+(\.\d+)?[GMT]$')
_ITEM_GROUPS = {v for v, _ in Chip.ITEM_GROUP_CHOICES}


class DraftError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ─────────────────────────────────────────────────────────── catalog

class Catalog:
    """Every known chip part number (deduplicated on the fuzzy key) and every MPN."""

    def __init__(self):
        self.parts = {}     # fuzzy key → {part, brand, slot_group, capacity, item_group}
        for c in Chip.objects.select_related('brand').order_by('id'):
            name = ' '.join((c.chip_mpn or '').split())
            k = fuzzy_key(name)
            if not k:
                continue
            e = self.parts.setdefault(k, {'part': name, 'brand': '', 'slot_group': '', 'capacity': None,
                                          'item_group': '', 'chip_type': '', 'description': '',
                                          'piece_cost': None})
            if c.chip_type and not e['chip_type']:
                e['chip_type'] = c.chip_type
            if c.description and not e['description']:
                e['description'] = c.description
            # Only a per-piece chip's price is a piece price (a per-board chip's chip_cost is
            # its share of the board's cut fee).
            if c.variable_qty and c.chip_cost is not None and e['piece_cost'] is None:
                e['piece_cost'] = c.chip_cost
            if c.brand_id and not e['brand']:
                e['brand'] = c.brand.name
            g = (c.slot_group or '').strip()
            if g and not c.variable_qty and not e['slot_group']:
                e['slot_group'] = g
                if _CAPACITY_SHAPED.match(g.upper()):
                    e['capacity'] = g.upper()
            if c.item_group and not e['item_group']:
                e['item_group'] = c.item_group
        self.mpns = list(MPN.objects.order_by('name').values_list('id', 'name'))
        self.brands = {b.upper(): b for b in ChipBrand.objects.values_list('name', flat=True)}
        self.corrections = list(ChecklistCorrection.objects.filter(kind='chip_model')
                                .values_list('raw_text', 'resolved'))

    def find(self, text):
        """The catalog entry for a written part number: same fuzzy key, else a unique
        guarded-prefix match (same_part). None when unknown or ambiguous."""
        k = fuzzy_key(text)
        if not k:
            return None
        if k in self.parts:
            return self.parts[k]
        hits = [e for e in self.parts.values() if same_part(e['part'], text)]
        return hits[0] if len(hits) == 1 else None

    def only_part_of(self, brand):
        """The brand's one part in the catalog, or None when it has none or several."""
        b = (brand or '').upper()
        hits = {e['part'] for e in self.parts.values() if b and (e['brand'] or '').upper() == b}
        return hits.pop() if len(hits) == 1 else None

    def suggest(self, text, limit=3):
        k = fuzzy_key(text)
        if not k:
            return []
        from difflib import SequenceMatcher
        scored = sorted(((SequenceMatcher(None, k, pk).ratio(), e['part']) for pk, e in self.parts.items()),
                        reverse=True)
        return [p for s, p in scored[:limit] if s >= SUGGEST_PART]

    def is_brand(self, text):
        """A known chip brand or an owner abbreviation of one."""
        t = ' '.join((text or '').split())
        return bool(t) and (t.upper() in self.brands or bool(ChecklistCorrection.lookup('brand_abbrev', t)))

    def brand_like(self, text):
        """A cell that is only a brand, allowing a slip of the pen ('BKOADCOM'): the canonical
        brand name, or None. Only for a whole cell — never to split words off a part."""
        t = ' '.join((text or '').split())
        if self.is_brand(t):
            return self.brand_name(t)
        if len(fuzzy_key(t)) < 5:
            return None
        hits = [b for b in self.brands.values() if candidate_score(t, b) >= AUTO_PICK]
        return hits[0] if len(hits) == 1 else None

    def brand_name(self, text):
        """Written brand → canonical name: owner abbreviation, else an existing ChipBrand
        (case-insensitive), else the text as written."""
        t = ' '.join((text or '').split())
        if not t:
            return ''
        abbrev = ChecklistCorrection.lookup('brand_abbrev', t)
        if abbrev:
            return self.brands.get(abbrev.upper(), abbrev)
        return self.brands.get(t.upper(), t)


# ─────────────────────────────────────────────────────────── helpers

def _row_index(row):
    tail = (row.barcode or '').rsplit('-', 1)[-1]
    return int(tail) if tail.isdigit() else None


def _has_content(row):
    return bool((row.model or '').strip() or (row.brand or '').strip() or row.qty is not None
                or row.chip_id or row.is_ng)


def _snapshot(row):
    return {'brand': row.brand or '', 'model': row.model or '', 'qty': row.qty}


def _state(row):
    """What apply_draft writes on a row — the journal's before/after."""
    return {'brand': row.brand or '', 'model': row.model or '', 'qty': row.qty, 'chip_id': row.chip_id,
            'is_ng': bool(row.is_ng)}


def _same_state(row, after):
    """The row still holds what a confirm wrote (journals written before is_ng was tracked
    have no 'is_ng' key: compare only the keys the journal has)."""
    now = _state(row)
    return all(now.get(k) == v for k, v in after.items())


def _as_qty(v):
    if v in (None, ''):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise DraftError(f'Not a whole number: {v!r}')
    if n < 0:
        raise DraftError(f'Negative quantity: {n}')
    return n


def _pallet_label(p):
    return p.licence_number or f'Pallet #{p.pallet_seq}'


def match_pallet(so, label_barcode):
    """The pallet of `so` whose label text the sheet shows ('06LP00083239-9' is the
    composed barcode 'S06-000979-06LP00083239-9' minus the SO). Unique match or None."""
    k = fuzzy_key(label_barcode)
    if not k:
        return None
    hits = []
    for p in so.pallets.select_related('so'):
        full = fuzzy_key(p.compose_barcode())
        own = fuzzy_key(f'{p.licence_number}{p.gateload_number}')
        if k in (full, own) or (own and full.endswith(k) and len(k) >= len(own)):
            hits.append(p)
    return hits[0] if len(hits) == 1 else None


def label_so_reading(read, so_number):
    """The SO read off the label vs. the order: None (same, or nothing read), 'cut' (the
    sticker is cut: 'S05-00065' of S05-000657) or 'other'. One digit different is NOT
    forgiven: SO numbers run in sequence, so that is usually another order's sheet."""
    rk, sk = fuzzy_key(read), fuzzy_key(so_number)
    if not rk or rk == sk:
        return None
    return 'cut' if len(rk) >= len(sk) - 2 and sk.startswith(rk) else 'other'


def near_pallet(so, label_barcode):
    """The one pallet of `so` whose label differs from the reading by a single character
    (printed 05LP00092201-15 read as 06LP00092201-15). None when it's not exactly one."""
    k = fuzzy_key(label_barcode)
    if len(k) < 8:
        return None
    hits = []
    for p in so.pallets.select_related('so'):
        own = fuzzy_key(f'{p.licence_number}{p.gateload_number}')
        if len(own) == len(k) and sum(a != b for a, b in zip(own, k)) == 1:
            hits.append(p)
    return hits[0] if len(hits) == 1 else None


def _merge_overrides(prev, new):
    out = {'lines': {}, 'mpns': {}, 'capacity': {}}
    for src in (prev or {}, new or {}):
        for section in out:
            for k, v in (src.get(section) or {}).items():
                if isinstance(v, dict) and isinstance(out[section].get(str(k)), dict):
                    out[section][str(k)] = {**out[section][str(k)], **v}
                else:
                    out[section][str(k)] = v
    return out


# ─────────────────────────────────────────────────────────── build

def build_draft(scan, pallet=None, overrides=None, previous=None):
    """Turn scan.transcription into a draft against the current database state.
    Writes nothing (the preview runs inside a rolled-back savepoint)."""
    t = scan.transcription or {}
    so = scan.so
    cat = Catalog()
    ov = _merge_overrides((previous or {}).get('overrides'), overrides)
    prev = previous or {}

    errors, warnings = [], []
    label_in = t.get('label') or {}
    label = {
        'so_number': label_in.get('so_number', ''),
        'pallet_barcode': label_in.get('pallet_barcode', ''),
        'weight_text': label_in.get('weight_text', ''),
        'weight': parse_weight(label_in.get('weight_text', '')),
        'stored_weight': None, 'weight_mismatch': False,
    }
    so_read = label_so_reading(label['so_number'], so.so_number)
    if so_read == 'cut':
        warnings.append(f"The label's SO was read as '{label['so_number']}' (cut off); "
                        f"taken as {so.so_number}.")
    elif so_read == 'other':
        errors.append(f"This sheet belongs to {label['so_number']}, not {so.so_number}.")

    if pallet is None and prev.get('pallet_id'):
        pallet = so.pallets.filter(pk=prev['pallet_id']).first()
    if pallet is None:
        pallet = match_pallet(so, label['pallet_barcode'])
    if pallet is None:
        pallet = near_pallet(so, label['pallet_barcode'])
        if pallet is not None:
            label['pallet_near'] = True
            warnings.append(f"The label was read as '{label['pallet_barcode']}'; picked the pallet "
                            f"{pallet.compose_barcode()} (one character different). Check it is the right pallet.")
    anchor = so.switch_anchor()
    if pallet is not None and anchor is not None and pallet.is_switch and pallet.pk != anchor.pk:
        pallet = anchor
        warnings.append(f"Switch sheets go on {_pallet_label(anchor)} (the switch group's first pallet); "
                        f"moved there.")
    switch = pallet is not None and anchor is not None and pallet.pk == anchor.pk
    if pallet is None:
        errors.append(f"No pallet of {so.so_number} matches the label '{label['pallet_barcode']}'. "
                      f"Pick the pallet.")
    else:
        label['stored_weight'] = float(pallet.actual_weight or pallet.in_weight_gross or 0)
        if label['weight'] is not None and abs(label['weight'] - label['stored_weight']) > WEIGHT_TOLERANCE:
            label['weight_mismatch'] = True
            warnings.append(f"Label weight {label['weight_text']} differs from the stored "
                            f"{label['stored_weight']:g} lb (not changed).")

    # ── lines: resolve parts first; header braces refer to them ('AL', '1G')
    lines = []
    groups_in = _real_groups(t.get('header_groups') or [], label_in, so.so_number)
    sheet_parts = [norm(p) for p in header_parts(groups_in)]
    for raw in t.get('lines') or []:
        idx = raw.get('index')
        lo = (ov['lines'].get(str(idx)) or {}) if idx is not None else {}
        lines.append(_resolve_line(raw, lo, cat, ov['capacity'], sheet_parts))
    lines.sort(key=lambda l: (l['index'] is None, l['index'] or 0))
    _parts_from_their_board(lines, cat, ov['capacity'])
    lines += _ng_lines(t.get('lines') or [], lines, pallet, ov)

    header_classes = []
    for g in groups_in:
        for it in g.get('items') or []:
            c = capacity_class(it.get('text', ''))
            if c and c not in header_classes:
                header_classes.append(c)

    # ── header groups → MPNs and their chips
    mpns, referenced = [], set()
    prev_mpns = {m['key']: m for m in prev.get('mpns', [])}
    current_on_pallet = {}
    if pallet is not None:
        current_on_pallet = {r.mpn_id: r for r in pallet.pallet_mpns.select_related('mpn')}
    if switch:
        # A switch sheet: no board notes (the header is left blank, anything read there is
        # ignored); every part is a per-piece chip of NETWORK-SWITCH-MIXED.
        groups_in = []
        parts = list(dict.fromkeys(l['part'] for l in lines if l['part']))
        g = {'mpn_id': MPN.switch_mpn().id, 'mpn_text': SWITCH_MPN_NAME, 'mpn_confidence': 'high',
             'mixed': True, 'board_qty': None, 'board_qty_confidence': 'high',
             'items': [{'text': p, 'confidence': 'high'} for p in parts]}
        m = _mixed_group(g, ov, prev_mpns, lines, cat, current_on_pallet, referenced)
        for c in m['chips']:
            if not c['exists']:
                e = cat.find(c['part']) or {}
                c['chip_type'] = e.get('chip_type', '')
                c['description'] = e.get('description', '')
                c['chip_cost'] = str(e['piece_cost']) if e.get('piece_cost') is not None else None
                if c['chip_cost'] is None:
                    c['note'] = 'no price yet — bills $0 until one is set'
        mpns.append(m)
    for gi, g in enumerate(groups_in):
        key = f'g{gi + 1}'
        mpns.append(_resolve_group(key, g, ov['mpns'].get(key) or {}, prev_mpns.get(key),
                                   lines, cat, current_on_pallet, referenced,
                                   taken={m['mpn_id'] for m in mpns if m['mpn_id']}))
    if not groups_in and not switch:
        # No board types written (a pallet of mixed parts): take them from the parts.
        inferred = _infer_groups(lines, current_on_pallet)
        if _fill_from_boards(lines, inferred, cat, ov['capacity']):
            inferred = _infer_groups(lines, current_on_pallet)
        for g in inferred:
            mpns.append(_mixed_group(g, ov, prev_mpns, lines, cat, current_on_pallet, referenced))
        if inferred:
            warnings.append('No board types are written on this sheet; taken from the parts: '
                            + ', '.join(f"{g['mpn_text']} ({', '.join(i['text'] for i in g['items'])})"
                                        for g in inferred) + '. Check them.')
    # One board type per name: a second group with the same name is a variant whose suffix
    # (841631-001-X) was lost in reading, or the owner typed a name that is already used.
    seen = {}
    for m in mpns:
        if m.get('skip'):
            continue
        k = mpn_key(m['name'] or m['text'])
        if m['match'] == 'dup' or (m['match'] == 'new' and k in seen):
            errors.append(f"Board {m['text']} is written twice on the sheet. The second one is a different "
                          f"board (a made-up number such as {m['text']}-X) — type its name.")
        elif k and k in seen:
            errors.append(f"Two board types are both named {m['name'] or m['text']} — give each its own name.")
        elif k and not m['mpn_id']:
            same = next((name for _, name in cat.mpns if mpn_key(name) == k), None)
            if same:     # 'New MPN 841631-001' would duplicate the catalog's SP#841631-001
                errors.append(f"{m['name']} already exists as {same} — pick {same} in the list "
                              f"instead of a new MPN.")
        seen.setdefault(k, m['key'])

    # A line nobody's brace names and with no class may be an unclassified memory part.
    for l in lines:
        if l['part'] and not l['capacity'] and fuzzy_key(l['part']) not in referenced and header_classes:
            l['yellow'].append('capacity')
            l['capacity_options'] = header_classes

    matched_ids = {m['mpn_id'] for m in mpns if m['mpn_id']}
    missing = [{'mpn_id': r.mpn_id, 'name': r.mpn.name, 'board_qty': r.board_qty}
               for r in current_on_pallet.values() if r.mpn_id not in matched_ids]
    if missing:
        warnings.append('On the pallet but not on the sheet (kept): ' + ', '.join(m['name'] for m in missing))

    delete_rows, extra_rows = [], []
    if pallet is not None:
        delete_rows, extra_rows = _plan_rows(pallet, lines, prev)
    else:
        for l in lines:
            l['action'], l['flag'] = 'flag', 'Pick the pallet first.'

    draft = {
        'pallet_id': pallet.id if pallet else None,
        'pallet_options': [{'id': p.id, 'label': _pallet_label(p), 'barcode': p.compose_barcode()}
                           for p in so.pallets.select_related('so').order_by('pallet_seq')],
        'errors': errors, 'warnings': warnings, 'label': label,
        'mpns': mpns, 'missing_pallet_mpns': missing, 'lines': lines,
        'delete_rows': delete_rows, 'extra_rows': extra_rows,
        'capacity_classes': header_classes, 'overrides': ov,
        'notes': t.get('notes', ''), 'switch': switch,
    }
    draft['initial'] = prev.get('initial') or _initial_snapshot(draft)
    draft['check'] = preview_check(pallet, draft) if pallet is not None else {'status': 'none', 'slots': [],
                                                                              'modules': [], 'unmatched': []}
    return draft


def _mixed_group(g, ov, prev_mpns, lines, cat, current_on_pallet, referenced):
    """A board type taken from the parts (`_infer_groups`, or a switch sheet's
    NETWORK-SWITCH-MIXED), resolved like a header group."""
    key = f"m{g['mpn_id']}"
    prev_m = prev_mpns.get(key) or {}
    m = _resolve_group(key, g, ov['mpns'].get(key) or {}, prev_m, lines, cat, current_on_pallet, referenced)
    m['inferred'], m['mixed'] = True, g['mixed']
    if g['mixed']:
        # The catch-all board: its chips have no per-board count. New parts go in
        # ticked (that is what this board is for), as modules like the rest.
        was = {fuzzy_key(c['part']): c.get('apply') for c in prev_m.get('chips', [])}
        for c in m['chips']:
            if not c['exists']:
                c['variable_qty'] = True
                c['apply'] = True if was.get(fuzzy_key(c['part'])) is None else bool(was[fuzzy_key(c['part'])])
        m['yellow'] = [y for y in m['yellow'] if y != 'board_qty']
    return m


def _resolve_line(raw, lo, cat, cap_overrides, sheet_parts=()):
    raw_model = ' '.join((raw.get('model_text') or '').split())
    brand_text = raw.get('brand_text') or ''
    yellow = []
    # A brand written into the model cell ("ASPEED AST2400").
    toks = raw_model.split(' ')
    if not brand_text and len(toks) > 1 and not cat.find(raw_model) and (
            cat.find(' '.join(toks[1:])) or cat.is_brand(toks[0])):
        brand_text, raw_model = toks[0], ' '.join(toks[1:])

    only_brand = None if brand_text or 'part' in lo else cat.brand_like(raw_model)
    if only_brand:
        # Only the brand line was read ('Broadcom', 'BKOADCOM'); its part line was lost. The
        # part may still come from the sheet's board (_parts_from_their_board).
        brand_text, raw_model = only_brand, ''

    candidates = [c for c in (raw.get('model_candidates') or []) if c]
    if 'part' in lo:
        part, source = ' '.join(str(lo['part']).split()), 'owner'
        ptoks = part.split(' ')
        if len(ptoks) > 1 and cat.is_brand(ptoks[0]) and not cat.find(part):   # "Toshiba THGBR2G5D1JA00"
            brand_text, part = ptoks[0], ' '.join(ptoks[1:])
        e = cat.find(part)
        if e and fuzzy_key(e['part']) == fuzzy_key(part):
            part = e['part']
    elif not raw_model:
        part, source = '', 'blank'
    else:
        part, source = _resolve_part(raw_model, candidates, cat, sheet_parts)
        # "3相" under MELLANOX: the part is unreadable but the brand was read, and that
        # brand has only one part we know of — take it (yellow, the owner checks).
        if source in ('near', 'unknown') and _garbled(raw_model) and brand_text:
            only = cat.only_part_of(cat.brand_name(brand_text))
            if only:
                part, source = only, 'brand'
    if source in ('candidate', 'near', 'unknown', 'brand') or raw.get('model_confidence') == 'low':
        yellow.append('part')
    sugg = []
    if source in ('candidate', 'near', 'unknown'):
        sugg = list(dict.fromkeys([*(e['part'] for e in (cat.find(c) for c in candidates) if e),
                                   *(res for was, res in cat.corrections      # '86B24x9 PC3' ~ '8GB 2Rx8 PC3'
                                     if candidate_score(raw_model, was) >= CANDIDATE_MIN),
                                   *cat.suggest(raw_model)]))
        sugg = [s for s in sugg if fuzzy_key(s) != fuzzy_key(part)]

    qty = lo['qty'] if 'qty' in lo else raw.get('qty')
    if qty is None or (raw.get('qty_confidence') == 'low' and 'qty' not in lo):
        yellow.append('qty')
    if raw.get('index') is None:
        yellow.append('index')

    entry = cat.find(part) if part else None
    brand = lo['brand'] if 'brand' in lo else (cat.brand_name(brand_text) or (entry['brand'] if entry else ''))

    capacity, cap_source = None, None
    if part:
        capacity, cap_source = classify_capacity(part, cat, cap_overrides)
    return {
        'index': raw.get('index'), 'column': raw.get('column', 'left'),
        'brand': brand, 'part': part, 'raw_model': raw.get('model_text') or '', 'part_source': source,
        'qty': qty, 'capacity': capacity, 'capacity_source': cap_source, 'capacity_options': [],
        'candidates': sugg, 'yellow': yellow,
        'action': None, 'row_id': None, 'existing': None, 'use_sheet': False, 'flag': '',
    }


_FORM_WORDS = re.compile(r'日期|抄写|抄寫|客户|客戶|型号|型號|数量|數量|牌子')


def _real_groups(groups, label, so_number):
    """Header groups that are board notes, not the pallet sticker or the printed form caught
    in the header crop ('0657' / '94-6' off the label of S05-000657 05LP00076594-6, '日期:')."""
    stamp = fuzzy_key(f"{so_number} {label.get('so_number', '')} {label.get('pallet_barcode', '')}")
    out = []
    for g in groups:
        text = g.get('mpn_text') or ''
        k = fuzzy_key(text)
        if _FORM_WORDS.search(text) and len(k) < 4:
            continue
        if k and stamp and k in stamp and all(fuzzy_key(it.get('text')) in stamp
                                              for it in g.get('items') or []):
            continue
        out.append(g)
    return out


def _fill_from_boards(lines, groups, cat, cap_overrides):
    """Board types taken from the parts: an unrecognised line ('86K 28X8 PC3', 'TY995') is
    most likely one of those boards' parts that the sheet doesn't name yet. Take the one it
    is clearly closest to (its own spelling or a learned reading of it), yellow."""
    boards = [g['mpn_id'] for g in groups if not g['mixed']]
    todo = [l for l in lines if l['part'] and l['part_source'] in ('unknown', 'near')]
    if not boards or not todo:
        return False
    names, slot = {}, {}
    for p, g in Chip.objects.filter(mpn_id__in=boards).values_list('chip_mpn', 'slot_group'):
        names[fuzzy_key(p)] = ' '.join(p.split())
        if (g or '').strip():
            slot[fuzzy_key(p)] = g.strip().upper()
    taken = {fuzzy_key(l['part']) for l in lines if l['part'] and l['part_source'] not in ('unknown', 'near')}
    spellings = {k: [p] + [was for was, res in cat.corrections if fuzzy_key(res) == k] for k, p in names.items()}
    changed = False
    for l in todo:
        scores = sorted(((max(candidate_score(l['part'], s) for s in spellings[k]), k)
                         for k in names if k not in taken), reverse=True)
        close = len(scores) > 1 and scores[0][0] - scores[1][0] < 0.1
        # two near-equal alternates of ONE slot (SH9M8GP1ATIOT / SH9M8GP1AT101): either counts
        # the same — take the closer one
        if close and slot.get(scores[0][1]) and slot.get(scores[0][1]) == slot.get(scores[1][1]):
            close = len(scores) > 2 and scores[0][0] - scores[2][0] < 0.1
        if not scores or scores[0][0] < CANDIDATE_MIN or close:
            continue
        k = scores[0][1]
        e = cat.find(names[k]) or {'part': names[k], 'brand': ''}
        l['part'], l['part_source'] = e['part'], 'board'
        l['brand'] = l['brand'] or e['brand']
        l['candidates'] = []
        if 'part' not in l['yellow']:
            l['yellow'].append('part')
        l['capacity'], l['capacity_source'] = classify_capacity(l['part'], cat, cap_overrides)
        taken.add(k)
        changed = True
    return changed


def _parts_from_their_board(lines, cat, cap_overrides):
    """A line where only the brand was read ('Broadcom', the part line lost): the boards the
    sheet's other known parts sit on are its board; if that brand has exactly one part
    there, that is the part (yellow, the owner checks)."""
    todo = [l for l in lines if not l['part'] and l['brand'] and l['part_source'] == 'blank']
    if not todo:
        return
    known = {fuzzy_key(l['part']) for l in lines if l['part'] and cat.find(l['part'])}
    by_mpn = {}
    for mid, part, var, brand in Chip.objects.exclude(mpn=None).values_list(
            'mpn_id', 'chip_mpn', 'variable_qty', 'brand__name'):
        by_mpn.setdefault(mid, []).append((fuzzy_key(part), ' '.join(part.split()), var, (brand or '').upper()))
    boards = [cs for cs in by_mpn.values()
              if not all(v for _, _, v, _ in cs) and any(k in known for k, _, _, _ in cs)]
    for l in todo:
        hits = {k: p for cs in boards for k, p, _, b in cs if b == l['brand'].upper()}
        if len(hits) == 1:
            e = cat.find(next(iter(hits.values())))
            l['part'], l['part_source'] = e['part'], 'brand'
            l['brand'] = e['brand'] or l['brand']
            if 'part' not in l['yellow']:
                l['yellow'].append('part')
            l['capacity'], l['capacity_source'] = classify_capacity(l['part'], cat, cap_overrides)


def _garbled(text):
    """Not a part number at all: non-Latin characters or under four letters/digits."""
    return any(ord(ch) > 127 for ch in text or '') or len(fuzzy_key(text)) < 4


def _resolve_part(text, candidates, cat, sheet_parts=()):
    fixed = ChecklistCorrection.lookup('chip_model', text)
    if fixed:
        e = cat.find(fixed)
        return (e['part'] if e else fixed), 'correction'
    e = cat.find(text)
    if e:
        return e['part'], 'catalog'
    candidates = [c for c in candidates if candidate_score(text, c) >= AUTO_PICK]   # the rest stay suggestions
    # a candidate the owner has renamed (SH9M8GP1AT101 → SH9M8GP1ATIOT) stands for its new name
    candidates = [ChecklistCorrection.lookup('chip_model', c) or c for c in candidates]
    for c in candidates:
        e = cat.find(c)
        if e:
            return e['part'], 'candidate'
    # Not in the catalog yet, but spelled out in this sheet's header braces (a new chip).
    for c in candidates:
        hit = next((p for p in sheet_parts if fuzzy_key(p) == fuzzy_key(c)), None)
        if hit:
            return hit, 'candidate'
    near = cat.suggest(text, limit=1)
    if near:
        return norm(text), 'near'
    return norm(text), 'unknown'


def classify_capacity(part, cat, cap_overrides=None):
    """Memory capacity class of a part: owner override, the catalog's slot_group, the
    owner-confirmed dictionary, decoding the number. (None, None) when it isn't known."""
    for k, v in (cap_overrides or {}).items():
        if same_part(k, part):
            return (v or None), 'owner'
    e = cat.find(part)
    if e and e['capacity']:
        return e['capacity'], 'catalog'
    d = ChecklistCorrection.lookup('capacity_class', part)
    if d:
        return d, 'dictionary'
    d = decode_capacity(part)
    if d:
        return d, 'decoded'
    return None, None


def _resolve_group(key, g, ov, prev, lines, cat, current_on_pallet, referenced, taken=()):
    text = ' '.join((g.get('mpn_text') or '').split())
    yellow, suggestions = [], []
    scored = sorted(((similarity(text, name), mid, name) for mid, name in cat.mpns), reverse=True)
    suggestions = [{'id': mid, 'name': name, 'score': round(s, 2)} for s, mid, name in scored[:3] if s >= SUGGEST_MPN]

    mpn_id, new_name, match = None, '', 'new'
    if 'mpn_id' in ov or 'new_name' in ov:
        mpn_id = ov.get('mpn_id') or None
        new_name = '' if mpn_id else ' '.join(str(ov.get('new_name') or text).split())
        match = 'owner'
    else:
        fixed = ChecklistCorrection.lookup('mpn_name', text)
        exact = [mid for mid, name in cat.mpns if mpn_key(name) == mpn_key(text)]
        fixed_id = next((mid for mid, name in cat.mpns if fixed and name.upper() == fixed.upper()), None)
        if fixed_id:
            mpn_id, match = fixed_id, 'correction'
        elif len(exact) == 1:
            mpn_id, match = exact[0], 'exact'
        elif scored and scored[0][0] >= NEAR_MPN and (len(scored) < 2 or scored[0][0] > scored[1][0]):
            mpn_id, match = scored[0][1], 'near'
        else:
            new_name = text
        if mpn_id and mpn_id in taken:      # already an earlier group's board: a variant, name it
            mpn_id, match, new_name = None, 'dup', text
    if match in ('near', 'new', 'dup') or g.get('mpn_confidence') == 'low':
        yellow.append('mpn')
    name = dict(cat.mpns).get(mpn_id, '') if mpn_id else new_name

    board_qty = ov['board_qty'] if 'board_qty' in ov else g.get('board_qty')
    if board_qty is None or (g.get('board_qty_confidence') == 'low' and 'board_qty' not in ov):
        yellow.append('board_qty')
    row = current_on_pallet.get(mpn_id) if mpn_id else None
    current = row.board_qty if row else None
    conflict = row is not None and current is not None and current != board_qty
    choice = (prev or {}).get('board_qty_choice') if prev and prev.get('mpn_id') == mpn_id else None
    choice = choice or ('keep' if conflict else 'sheet')
    if conflict and 'board_qty' not in yellow:
        yellow.append('board_qty')

    existing = list(MPN.objects.get(pk=mpn_id).chips.all()) if mpn_id else []
    is_new = mpn_id is None
    prev_apply = {fuzzy_key(c['part']): c.get('apply') for c in (prev or {}).get('chips', [])}
    chips, unresolved, notes = [], [], []
    item_overrides = ov.get('items') or {}
    for it in g.get('items') or []:
        itext = ' '.join((it.get('text') or '').split())
        if not itext:
            continue
        resolved, why = _resolve_item(itext, item_overrides.get(itext), lines, cat)
        if why:
            if why.startswith('unresolved'):
                unresolved.append({'text': itext, 'options': [l['part'] for l in lines if l['part']]})
            else:
                notes.append(why)
        count = it.get('count') if len(resolved) == 1 else None
        for part, brand, slot_group, item_group, is_ref in resolved:
            if is_ref:
                referenced.add(fuzzy_key(part))
            k = fuzzy_key(part)
            if any(fuzzy_key(c['part']) == k for c in chips):
                continue
            have = next((c for c in existing if same_part(c.chip_mpn, part)), None)
            if have:
                note = ''
                if slot_group and (have.slot_group or '').strip() != slot_group:
                    note = f"stored slot group is '{have.slot_group or ''}' (not changed)"
                chips.append({'part': have.chip_mpn, 'brand': have.brand.name if have.brand_id else '',
                              'slot_group': have.slot_group or '', 'item_group': have.item_group or '',
                              'exists': True, 'apply': False, 'shared': False, 'note': note, 'count': count})
            else:
                apply = prev_apply.get(k)
                chips.append({'part': part, 'brand': brand, 'slot_group': slot_group, 'item_group': item_group,
                              'exists': False, 'apply': is_new if apply is None else bool(apply),
                              'shared': not is_new, 'note': '', 'count': count})
    _mark_alternates(chips, board_qty)
    return {
        'key': key, 'text': text, 'board_qty': board_qty, 'current_board_qty': current,
        'board_qty_choice': choice, 'match': match, 'mpn_id': mpn_id, 'new_name': new_name, 'name': name,
        'suggestions': suggestions, 'yellow': yellow, 'skip': bool((prev or {}).get('skip')),
        'chips': chips, 'unresolved': unresolved, 'notes': notes,
    }


def _ng_lines(raw_lines, lines, pallet, ov):
    """'不良 5' under sticker #3: those chips are an NG checklist line of their own, with
    the same part. It gets the next numbers after the sheet's stickers and the pallet's
    rows (a label to print later); its part follows #3's, its qty can be corrected."""
    wanted = [(r['index'], r['ng_qty']) for r in raw_lines if r.get('ng_qty') and r.get('index') is not None]
    if not wanted:
        return []
    top = max([l['index'] for l in lines if l['index'] is not None] or [0])
    if pallet is not None:
        top = max(top, Checklist.next_index(pallet) - 1)
    out = []
    for k, (src, n) in enumerate(sorted(wanted)):
        parent = next((l for l in lines if l['index'] == src), None)
        if parent is None:
            continue
        i = top + 1 + k
        lo = ov['lines'].get(str(i)) or {}
        qty = lo['qty'] if 'qty' in lo else n
        out.append({**parent, 'index': i, 'qty': qty, 'ng': True, 'ng_of': src,
                    'yellow': [] if 'qty' in lo else ['qty'], 'candidates': [], 'raw_model': parent['raw_model'],
                    'action': None, 'row_id': None, 'existing': None, 'use_sheet': False, 'flag': ''})
    return out


def _infer_groups(lines, current_on_pallet):
    """Board types for a sheet with none written. Candidates: the pallet's own board types,
    else every catalog MPN. A part found on exactly one ordinary board type (one with a
    per-board count), on no catch-all and not a memory part goes to that board, with its line qty as the board
    count (one per board, yellow) — but only when every fixed-count, non-memory slot of that
    board is on the sheet (one FPGA shared with another switch doesn't make a mixed sheet that
    board). Other parts that board already holds (its memory, its RAM sticks) go with it.
    Everything else goes to the catch-all board — an MPN whose chips are all variable-qty, like
    DEVICE-MIXED — the one already holding most of them."""
    parts = [l for l in lines if l['part']]
    if not parts:
        return []
    # The switch group's board type is only ever chosen for a switch sheet (build_draft).
    chips = Chip.objects.exclude(mpn=None).exclude(mpn__name=SWITCH_MPN_NAME)
    if current_on_pallet:
        chips = chips.filter(mpn_id__in=list(current_on_pallet))
    holders, mpn_chips, names, memory, slots = {}, {}, {}, set(), {}
    rows = list(chips.values_list('mpn_id', 'mpn__name', 'chip_mpn', 'variable_qty', 'slot_group'))
    for mid, name, part, var, slot in rows:
        names[mid] = name
        mpn_chips.setdefault(mid, []).append(var)
        holders.setdefault(fuzzy_key(part), set()).add(mid)
        if capacity_class(slot or ''):
            memory.add(fuzzy_key(part))     # memory sits on many boards: it never names one
    for mid, name, part, var, slot in rows:
        k = fuzzy_key(part)
        if k and not var and k not in memory:   # the board's fixed-count, non-memory slots
            slots.setdefault(mid, {}).setdefault((slot or '').strip().upper() or k, set()).add(k)
    if current_on_pallet:
        for mid, r in current_on_pallet.items():
            names.setdefault(mid, r.mpn.name)
    mixed = {mid for mid, v in mpn_chips.items() if v and all(v)}

    on_sheet = {fuzzy_key(l['part']) for l in parts}
    board_of, to_mixed = {}, []
    for l in parts:
        h = holders.get(fuzzy_key(l['part']), set())
        ordinary = h - mixed
        if len(ordinary) == 1 and not (h & mixed) and fuzzy_key(l['part']) not in memory and not l.get('capacity'):
            board_of.setdefault(next(iter(ordinary)), []).append(l)
        else:
            to_mixed.append(l)
    for mid in list(board_of):
        if not all(ks & on_sheet for ks in slots.get(mid, {}).values()):
            to_mixed += board_of.pop(mid)       # part of that board's chips only: not that board
    for l in list(to_mixed):
        h = holders.get(fuzzy_key(l['part']), set()) & set(board_of)
        if len(h) == 1:                         # memory / a RAM stick of a board found above
            board_of[next(iter(h))].append(l)
            to_mixed.remove(l)
    to_mixed.sort(key=lambda l: (l['index'] is None, l['index'] or 0))

    groups = []
    for mid, ls in board_of.items():
        fixed = [l for l in ls if fuzzy_key(l['part']) not in memory and not l.get('capacity')
                 and any(fuzzy_key(l['part']) in ks for ks in slots.get(mid, {}).values())]
        qtys = [l['qty'] for l in (fixed or ls) if l['qty'] is not None]
        groups.append({'mpn_id': mid, 'mpn_text': names[mid], 'mpn_confidence': 'low', 'mixed': False,
                       'board_qty': max(qtys) if qtys else None, 'board_qty_confidence': 'low',
                       'items': [{'text': l['part'], 'confidence': 'high'} for l in ls]})
    if to_mixed and mixed:
        def held(mid):
            return sum(1 for l in to_mixed if mid in holders.get(fuzzy_key(l['part']), set()))
        catch_all = max(sorted(mixed), key=lambda mid: (held(mid), len(mpn_chips[mid])))
        groups.append({'mpn_id': catch_all, 'mpn_text': names[catch_all], 'mpn_confidence': 'low', 'mixed': True,
                       'board_qty': None, 'board_qty_confidence': 'high',
                       'items': [{'text': l['part'], 'confidence': 'high'} for l in to_mixed]})
    return groups


def _mark_alternates(chips, board_qty):
    """Parts written with counts that are each below the board count and add up to it
    (95 boards: SLKM8 74 + SR3HG 21) are alternates for ONE slot: every board has one of
    them. New chips get the slot of the group (an existing chip's slot group, else the
    most common part's name); existing chips are never edited — the count check puts a
    part named like a slot group into that slot."""
    if not board_qty:
        return
    alts = [c for c in chips if c.get('count') and c['count'] < board_qty
            and not capacity_class(c.get('slot_group') or '')]
    if len(alts) < 2 or sum(c['count'] for c in alts) != board_qty:
        return
    by_count = sorted(alts, key=lambda c: (not c['exists'], -c['count']))
    anchor = next((c['slot_group'] for c in alts if c['exists'] and c['slot_group']), '') or by_count[0]['part']
    written = ' + '.join(f"{c['part']} {c['count']}" for c in alts)
    for c in alts:
        if not c['exists']:
            c['slot_group'] = anchor
            c['note'] = f"one slot with {', '.join(o['part'] for o in alts if o is not c)} ({written} = {board_qty} boards)"


def _resolve_item(text, override, lines, cat):
    """A brace entry → [(part, brand, slot_group, item_group, is_cpu_reference)], note."""
    def entry(part, brand=''):
        e = cat.find(part)
        line = next((l for l in lines if l['part'] and same_part(l['part'], part)), None)
        b = brand or (line['brand'] if line else '') or (e['brand'] if e else '')
        return (e['part'] if e else part), b, (e['slot_group'] if e and not e['capacity'] else ''), \
            (e['item_group'] if e else '')

    if override:
        p, b, sg, ig = entry(' '.join(str(override).split()))
        return [(p, b, sg, ig, True)], ''

    cls = capacity_class(text)
    if cls:
        parts = []
        for l in lines:
            if l['part'] and l['capacity'] == cls and not any(same_part(l['part'], p[0]) for p in parts):
                e = cat.find(l['part'])
                parts.append((l['part'], l['brand'] or (e['brand'] if e else ''), cls, 'Memory', False))
        return parts, ('' if parts else f'no {cls} line on this sheet')

    brand = ChecklistCorrection.lookup('brand_abbrev', text)
    if brand:
        parts = []
        for l in lines:
            e = cat.find(l['part']) if l['part'] else None
            if l['part'] and brand.upper() in ((l['brand'] or '').upper(), (e['brand'] if e else '').upper()):
                if not any(same_part(l['part'], p) for p in parts):
                    parts.append(l['part'])
        if len(parts) == 1:
            p, b, sg, ig = entry(parts[0], brand)
            return [(p, b, sg, ig, True)], ''
        return [], f'unresolved: {text} ({brand}) matches {len(parts)} lines'

    toks = text.split(' ')
    for k in range(len(toks)):
        suffix, prefix = ' '.join(toks[k:]), ' '.join(toks[:k])
        line = next((l for l in lines if l['part'] and same_part(l['part'], suffix)), None)
        if line:
            p, b, sg, ig = entry(line['part'], cat.brand_name(prefix))
            return [(p, b, sg, ig, True)], ''
        if cat.find(suffix):
            p, b, sg, ig = entry(cat.find(suffix)['part'], cat.brand_name(prefix))
            return [(p, b, sg, ig, True)], ''
    if len(text) <= 3 and text.isalpha():
        return [], f'unresolved: {text}'
    p, b, sg, ig = entry(norm(text))
    return [(p, b, sg, ig, True)], ''


def _plan_rows(pallet, lines, prev):
    rows = {}
    others = []
    for r in pallet.checklists.order_by('id'):
        i = _row_index(r)
        if i is None or i in rows:
            others.append(r)
        else:
            rows[i] = r
    prev_lines = {l['index']: l for l in prev.get('lines', [])}
    prev_del = {r['index']: r.get('apply') for r in prev.get('delete_rows', [])}

    seen = {}
    for l in lines:
        if l['index'] is not None:
            seen[l['index']] = seen.get(l['index'], 0) + 1
    next_i = Checklist.next_index(pallet)
    missing = sorted(i for i in seen if i not in rows)
    creatable, want = set(), next_i
    for i in missing:
        if i == want:
            creatable.add(i)
            want += 1

    for l in lines:
        i = l['index']
        if i is None:
            l['action'], l['flag'] = 'flag', 'No sticker number read — fix the # or leave it out.'
            continue
        if seen[i] > 1:
            l['action'], l['flag'] = 'flag', f'#{i} appears twice on the sheet.'
            continue
        row = rows.get(i)
        empty_line = not l['part'] and l['qty'] is None
        if row is None:
            if empty_line:
                l['action'], l['flag'] = 'flag', f'#{i} is blank on the sheet and not in the system.'
            elif i in creatable:
                l['action'] = 'create'
            else:
                gap = ', '.join(f'#{n}' for n in range(next_i, i) if n not in creatable) or f'#{next_i}'
                l['action'], l['flag'] = 'flag', (f'#{i} is not in the system and {gap} is missing before it; '
                                                  f'not created.')
            continue
        l['row_id'] = row.id
        if not _has_content(row):
            l['action'] = 'same' if empty_line else 'fill'
        elif same_part(row.model, l['part']) and row.qty == l['qty']:
            l['action'] = 'same'
        else:
            l['action'] = 'conflict'
            l['existing'] = _snapshot(row)
            p = prev_lines.get(i) or {}
            l['use_sheet'] = bool(p.get('use_sheet')) if p.get('action') == 'conflict' else False

    top = max(seen) if seen else 0
    delete_rows, extra_rows = [], []
    for i in sorted(rows):
        if i in seen:
            continue
        r = rows[i]
        if i > top and not _has_content(r):
            delete_rows.append({'row_id': r.id, 'index': i, 'barcode': r.barcode, 'apply': bool(prev_del.get(i))})
        else:
            extra_rows.append({'row_id': r.id, 'index': i, 'model': r.model, 'qty': r.qty,
                               'reason': 'has content' if _has_content(r) else 'skipped by the sheet'})
    # A delete is only offered for a trailing run of empty rows.
    if delete_rows and extra_rows:
        last_kept = max(e['index'] for e in extra_rows)
        for d in [d for d in delete_rows if d['index'] < last_kept]:
            delete_rows.remove(d)
            extra_rows.append({'row_id': d['row_id'], 'index': d['index'], 'model': '', 'qty': None,
                               'reason': 'empty, but rows after it have content'})
        extra_rows.sort(key=lambda e: e['index'])
    for r in others:
        extra_rows.append({'row_id': r.id, 'index': None, 'model': r.model, 'qty': r.qty,
                           'reason': 'barcode without a number'})
    return delete_rows, extra_rows


def _initial_snapshot(draft):
    return {
        'lines': {str(l['index']): {'raw_model': l['raw_model'], 'part': l['part'], 'source': l['part_source'],
                                    'capacity': l['capacity'], 'capacity_source': l['capacity_source']}
                  for l in draft['lines'] if l['index'] is not None},
        'mpns': {m['key']: {'text': m['text'], 'mpn_id': m['mpn_id'], 'name': m['name'], 'match': m['match']}
                 for m in draft['mpns']},
    }


# ─────────────────────────────────────────────────────────── apply

def apply_draft(pallet, draft):
    """Write the draft. One transaction; any problem → DraftError and nothing written.

    Re-validated here, not trusted from the draft: the target pallet, every MPN, a
    chip being missing before it is added, a row being empty before it is filled, a
    conflicting row still holding what the owner saw, numbering of created rows (only
    Checklist.next_index under a pallet lock), and every deletion being an empty
    trailing row. A line's chip is chosen here, from the pallet's own MPNs."""
    if draft.get('pallet_id') != pallet.id:
        raise DraftError('This draft is for a different pallet; rebuild it.')
    # A draft built before the order's switch group changed (flag turned on, pallets retyped)
    # would put board types or lines where the group doesn't allow them.
    anchor = pallet.so.switch_anchor()
    is_anchor = anchor is not None and anchor.pk == pallet.pk
    if bool(draft.get('switch')) != is_anchor or (anchor is not None and pallet.is_switch and not is_anchor):
        raise DraftError("The order's switch group changed since this draft was built; rebuild it.", 409)
    res = {'mpns_created': 0, 'chips_created': 0, 'brands_created': 0, 'pallet_mpns_created': 0,
           'pallet_mpns_updated': 0, 'filled': 0, 'replaced': 0, 'created': 0, 'deleted': 0}
    journal = res['journal'] = []          # every write, in order, for undo_confirm()
    with transaction.atomic():
        Pallet.objects.select_for_update().filter(pk=pallet.pk).first()
        brands = {}

        def brand_obj(name):
            name = ' '.join((name or '').split())
            if not name:
                return None
            if name.upper() not in brands:
                b = ChipBrand.objects.filter(name__iexact=name).first()
                if b is None:
                    b = ChipBrand.objects.create(name=name)
                    res['brands_created'] += 1
                    journal.append({'t': 'brand', 'id': b.id})
                brands[name.upper()] = b
            return brands[name.upper()]

        for m in draft.get('mpns') or []:
            if m.get('skip'):
                continue
            if m.get('mpn_id'):
                mpn = MPN.objects.filter(pk=m['mpn_id']).first()
                if mpn is None:
                    raise DraftError(f"MPN {m['mpn_id']} no longer exists; rebuild the draft.", 409)
            else:
                name = ' '.join((m.get('new_name') or '').split())
                if not name:
                    raise DraftError(f"Board type '{m.get('text', '')}' needs an MPN name.")
                mpn = MPN.objects.filter(name__iexact=name).first()
                if mpn is None:
                    mpn = MPN.objects.create(name=name[:100])
                    res['mpns_created'] += 1
                    journal.append({'t': 'mpn', 'id': mpn.id})
            have = list(mpn.chips.all())
            for c in m.get('chips') or []:
                part = ' '.join((c.get('part') or '').split())
                if c.get('exists') or not c.get('apply') or not part:
                    continue
                if any(same_part(h.chip_mpn, part) for h in have):
                    continue
                ig = c.get('item_group') if c.get('item_group') in _ITEM_GROUPS else ''
                have.append(Chip.objects.create(mpn=mpn, chip_mpn=part[:100], brand=brand_obj(c.get('brand')),
                                                slot_group=(c.get('slot_group') or '')[:50], item_group=ig, qty=1,
                                                variable_qty=bool(c.get('variable_qty')),
                                                chip_type=(c.get('chip_type') or '')[:100],
                                                description=c.get('description') or '',
                                                chip_cost=c.get('chip_cost') or None))
                res['chips_created'] += 1
                journal.append({'t': 'chip', 'id': have[-1].id})
            qty = _as_qty(m.get('board_qty'))
            row = PalletMPN.objects.filter(pallet=pallet, mpn=mpn).first()
            if row is None:
                pm = PalletMPN.objects.create(pallet=pallet, mpn=mpn, board_qty=qty)
                res['pallet_mpns_created'] += 1
                journal.append({'t': 'pm_new', 'id': pm.id, 'qty': qty})
            elif m.get('board_qty_choice', 'sheet') == 'sheet' and row.board_qty != qty:
                journal.append({'t': 'pm_set', 'id': row.id, 'before': row.board_qty, 'after': qty})
                row.board_qty = qty
                row.save(update_fields=['board_qty'])
                res['pallet_mpns_updated'] += 1

        rows = {}
        for r in pallet.checklists.select_related('chip').order_by('id'):
            i = _row_index(r)
            if i is not None and i not in rows:
                rows[i] = r
        pallet_chips = list(Chip.objects.filter(mpn__pallet_mpns__pallet=pallet).select_related('brand')
                            .order_by('id').distinct())

        def chip_for(part):
            k = fuzzy_key(part)
            return (next((c for c in pallet_chips if fuzzy_key(c.chip_mpn) == k), None)
                    or next((c for c in pallet_chips if same_part(c.chip_mpn, part)), None))

        def content(line):
            part = ' '.join((line.get('part') or '').split())
            qty = _as_qty(line.get('qty'))
            chip = chip_for(part) if part else None
            brand, model = Checklist.text_from_chip(chip) if chip else (line.get('brand') or '', part)
            return {'brand': brand.strip()[:100], 'model': model.strip()[:100], 'qty': qty, 'chip': chip,
                    'is_ng': bool(line.get('ng'))}

        sheet_top = 0
        creates = []
        for l in sorted(draft.get('lines') or [], key=lambda l: (l.get('index') is None, l.get('index') or 0)):
            act, i = l.get('action'), l.get('index')
            if i is not None:
                sheet_top = max(sheet_top, i)
            if act in ('flag', 'same'):
                continue
            if act not in ('fill', 'conflict', 'create'):
                raise DraftError(f'Unknown line action {act!r}.')
            if act == 'conflict' and not l.get('use_sheet'):
                continue
            c = content(l)
            if act == 'create':
                creates.append((i, c))
                continue
            row = rows.get(i)
            if row is None:
                raise DraftError(f'Checklist #{i} no longer exists; rebuild the draft.', 409)
            if act == 'fill' and _has_content(row):
                raise DraftError(f'Checklist #{i} was filled in after this draft was built; rebuild it.', 409)
            if act == 'conflict' and _snapshot(row) != (l.get('existing') or {}):
                raise DraftError(f'Checklist #{i} changed after this draft was built; rebuild it.', 409)
            old_chip, before, was_ng = row.chip, _state(row), row.is_ng
            row.brand, row.model, row.qty, row.chip = c['brand'], c['model'], c['qty'], c['chip']
            row.is_ng = c['is_ng'] or row.is_ng
            try:
                row.save(update_fields=['brand', 'model', 'qty', 'chip', 'is_ng'])
            except SoldStockError as e:
                raise DraftError(f'Checklist #{i}: {e}')
            journal.append({'t': 'row_set', 'id': row.id, 'barcode': row.barcode, 'before': before,
                            'after': _state(row)})
            if row.is_ng or was_ng:
                for ch in {old_chip, row.chip}:
                    PalletChipNG.recompute(pallet, ch)
            res['filled' if act == 'fill' else 'replaced'] += 1

        start = Checklist.next_index(pallet)
        for off, (i, c) in enumerate(sorted(creates, key=lambda x: x[0])):
            if i != start + off:
                raise DraftError(f'Checklist #{i} cannot be created: the next free number is #{start + off}.',
                                 409 if i > start + off else 400)
            new = Checklist.objects.create(pallet=pallet, barcode=Checklist.compose_barcode(pallet, i),
                                           brand=c['brand'], model=c['model'], qty=c['qty'], chip=c['chip'],
                                           is_ng=c['is_ng'])
            if new.is_ng:
                PalletChipNG.recompute(pallet, new.chip)
                res['ng'] = res.get('ng', 0) + (new.qty or 0)
            res['created'] += 1
            journal.append({'t': 'row_new', 'id': new.id, 'barcode': new.barcode, 'after': _state(new)})

        for d in draft.get('delete_rows') or []:
            if not d.get('apply'):
                continue
            row = rows.get(d.get('index'))
            if row is None:
                continue
            if _has_content(row):
                raise DraftError(f"Checklist #{d['index']} has content now; it was not deleted.", 409)
            if d['index'] <= sheet_top:
                raise DraftError(f"Checklist #{d['index']} is not after the sheet's last line; not deleted.")
            journal.append({'t': 'row_del', 'barcode': row.barcode})
            row.delete()
            res['deleted'] += 1
    return res


def _drop_if_unused(obj):
    """Delete a catalog object this confirm created, unless something now uses it."""
    try:
        with transaction.atomic():
            obj.delete()
    except (ProtectedError, IntegrityError):
        pass


def undo_confirm(pallet, result):
    """Reverse one confirm, newest write first. One transaction; DraftError (nothing changed)
    when a row or board count it wrote has been edited since, a line it wrote was sold in a
    bid, or the confirm predates the journal. Catalog additions (MPN, chip, brand) are
    removed only if nothing else uses them by now; corrections it taught are taken back."""
    journal = (result or {}).get('journal')
    if journal is None:
        raise DraftError('This photo was confirmed before undo existed, so it cannot be undone '
                         'automatically — edit the pallet by hand.')
    with transaction.atomic():
        Pallet.objects.select_for_update().filter(pk=pallet.pk).first()
        ng_chips = set()
        for e in reversed(journal):
            t = e['t']
            if t in ('row_set', 'row_new'):
                row = Checklist.objects.filter(pk=e['id'], pallet=pallet).first()
                name = f"#{_row_index(row) if row else e.get('barcode', '?')}"
                if row is None or not _same_state(row, e['after']):
                    raise DraftError(f'Checklist {name} was changed after this confirm, so it was not undone. '
                                     'Change it back by hand first, or edit the pallet directly.', 409)
                if t == 'row_new':
                    later = [i for i in (_row_index(r) for r in pallet.checklists.exclude(pk=row.pk))
                             if i is not None and i > (_row_index(row) or 0)]
                    if later:
                        raise DraftError(f'Checklist {name} is no longer the last line, so it was not removed.', 409)
                    if row.is_ng:
                        ng_chips.add(row.chip_id)
                    try:
                        row.delete()
                    except ProtectedError:
                        raise DraftError(f'Checklist {name} is already sold in a bid; release the bid first.', 409)
                    continue
                b = e['before']
                if row.is_ng or b.get('is_ng'):
                    ng_chips |= {row.chip_id, b['chip_id']}
                row.brand, row.model, row.qty, row.chip_id = b['brand'], b['model'], b['qty'], b['chip_id']
                row.is_ng = b.get('is_ng', row.is_ng)
                try:
                    row.save(update_fields=['brand', 'model', 'qty', 'chip', 'is_ng'])
                except SoldStockError as err:
                    raise DraftError(f'Checklist {name}: {err}', 409)
            elif t == 'row_del':
                if not pallet.checklists.filter(barcode=e['barcode']).exists():
                    Checklist.objects.create(pallet=pallet, barcode=e['barcode'])
            elif t in ('pm_new', 'pm_set'):
                pm = PalletMPN.objects.filter(pk=e['id'], pallet=pallet).select_related('mpn').first()
                want = e['qty'] if t == 'pm_new' else e['after']
                if pm is None:
                    if t == 'pm_new':
                        continue                      # already removed by hand
                    raise DraftError('A board type this confirm changed was removed since; undo refused.', 409)
                if pm.board_qty != want:
                    raise DraftError(f'The board count of {pm.mpn.name} was changed after this confirm '
                                     f'({want} → {pm.board_qty}), so it was not undone.', 409)
                if t == 'pm_new':
                    pm.delete()
                else:
                    pm.board_qty = e['before']
                    pm.save(update_fields=['board_qty'])
            elif t in ('chip', 'mpn', 'brand'):
                model = {'chip': Chip, 'mpn': MPN, 'brand': ChipBrand}[t]
                obj = model.objects.filter(pk=e['id']).first()
                if obj is None:
                    continue
                if t == 'mpn' and (obj.chips.exists() or obj.pallet_mpns.exists()):
                    continue
                _drop_if_unused(obj)
            elif t == 'corr':
                c = ChecklistCorrection.objects.filter(pk=e['id']).first()
                if c is None:
                    continue
                prev = e.get('prev')
                if prev is None and c.count <= 1:
                    c.delete()
                elif prev is None:
                    c.count -= 1
                    c.save(update_fields=['count'])
                else:
                    c.count, c.resolved, c.raw_text = prev['count'], prev['resolved'], prev['raw_text']
                    c.save(update_fields=['count', 'resolved', 'raw_text'])
            else:
                raise DraftError(f'Unknown journal entry {t!r}.')
        for cid in ng_chips - {None}:
            PalletChipNG.recompute(pallet, Chip.objects.filter(pk=cid).first())


class _Rollback(Exception):
    def __init__(self, check):
        self.check = check


def preview_check(pallet, draft):
    """checklist_check() of the state the draft would produce. Always rolled back."""
    if pallet is None:
        return {'status': 'none', 'slots': [], 'modules': [], 'unmatched': []}
    try:
        with transaction.atomic():
            fresh = Pallet.objects.select_related('so').get(pk=pallet.pk)
            apply_draft(fresh, draft)
            after = (Pallet.objects.prefetch_related('checklists', 'pallet_mpns__mpn__chips')
                     .get(pk=pallet.pk))
            raise _Rollback(after.checklist_check())
    except _Rollback as r:
        return r.check
    except DraftError as e:
        return {'status': 'error', 'error': str(e), 'slots': [], 'modules': [], 'unmatched': []}


# ─────────────────────────────────────────────────────────── learning

def learn_from_confirm(draft):
    """Corrections from what the owner settled on vs. the first reading.

    Recorded: a line's part number the owner changed, or a fuzzy/near reading they
    accepted; a capacity class they supplied; a header MPN they changed or a near-match
    they accepted; a brace entry they resolved by hand."""
    initial = draft.get('initial') or {}
    out = []
    for l in draft.get('lines') or []:
        if l.get('ng'):
            continue        # a copy of its sticker's line: learned there once
        first = (initial.get('lines') or {}).get(str(l.get('index'))) or {}
        raw, part = first.get('raw_model') or '', l.get('part') or ''
        if raw and part and l.get('action') != 'flag':
            changed = fuzzy_key(first.get('part')) != fuzzy_key(part)
            accepted = first.get('source') in ('candidate', 'near') and fuzzy_key(raw) != fuzzy_key(part)
            if changed or accepted:
                out.append(ChecklistCorrection.record('chip_model', raw, part))
        if part and l.get('capacity') and l.get('capacity_source') == 'owner':
            out.append(ChecklistCorrection.record('capacity_class', part, l['capacity']))
    names = dict(MPN.objects.values_list('id', 'name'))
    for m in draft.get('mpns') or []:
        if m.get('skip'):
            continue
        first = (initial.get('mpns') or {}).get(m.get('key')) or {}
        final = names.get(m.get('mpn_id')) if m.get('mpn_id') else (m.get('new_name') or '')
        text = m.get('text') or ''
        if text and final and mpn_key(text) != mpn_key(final):
            if first.get('mpn_id') != m.get('mpn_id') or first.get('match') in ('near', 'owner') \
                    or m.get('match') == 'owner':
                out.append(ChecklistCorrection.record('mpn_name', text, final))
        for itext, part in ((draft.get('overrides') or {}).get('mpns', {}).get(m.get('key'), {})
                            .get('items', {}) or {}).items():
            brand = next((c['brand'] for c in m.get('chips', []) if same_part(c['part'], part) and c['brand']), '')
            if len(itext) <= 3 and itext.isalpha() and brand:
                out.append(ChecklistCorrection.record('brand_abbrev', itext, brand))
            else:
                out.append(ChecklistCorrection.record('chip_model', itext, part))
    return [c for c in out if c]
