from datetime import timedelta

from django.db import models
from django.db.models import Sum
from django.utils import timezone


# The catch-all board type of an order's switch group (SO.switch_group): every chip per piece.
SWITCH_MPN_NAME = 'NETWORK-SWITCH-MIXED'


class SoldStockError(Exception):
    """A change would undo chips already allocated to a bid (Checklist.check_sold_stock)."""


class Vendor(models.Model):
    WEIGHT_RULE_CHOICES = [
        ('per_pallet', 'Per Pallet'),
        ('aggregated', 'Aggregated'),
    ]
    name = models.CharField(max_length=100, unique=True)
    default_weight_rule = models.CharField(
        max_length=20,
        choices=WEIGHT_RULE_CHOICES,
        default='per_pallet'
    )

    class Meta:
        db_table = 'vendor'
        ordering = ['name']

    def __str__(self):
        return self.name


class SO(models.Model):
    WEIGHT_RULE_CHOICES = Vendor.WEIGHT_RULE_CHOICES

    so_number = models.CharField(max_length=1000, unique=True, db_index=True)
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name='sos')
    weight_rule = models.CharField(max_length=20, blank=True)
    inbound_date = models.DateField()
    outbound_date = models.DateField(null=True, blank=True)
    # Tantalum is weighed once for the whole order, in the unit chosen with it. The export's
    # Bid_Template_Tantalum reports it as entered, in that unit.
    TANTALUM_UNIT_CHOICES = [('lb', 'lb'), ('g', 'g')]
    tantalum_weight = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    tantalum_unit = models.CharField(max_length=2, choices=TANTALUM_UNIT_CHOICES, default='lb')
    note = models.TextField(blank=True)
    # Network Switch pallets are one group: one 清單 on the first of them (the anchor), every
    # chip per piece on NETWORK-SWITCH-MIXED. Off for every order made before 2026-12-10.
    switch_group = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'so'
        ordering = ['-created_at']

    def __str__(self):
        return self.so_number

    @property
    def effective_weight_rule(self):
        return self.weight_rule or self.vendor.default_weight_rule

    @property
    def total_pallet_count(self):
        result = self.pallets.aggregate(total=Sum('qty'))['total']
        return result or 0

    @property
    def pallet_record_count(self):
        return self.pallets.count()

    @property
    def total_pallet_weight(self):
        # Gross (MSFT paperwork) per pallet; our own scale's weight until gross is filled in.
        total = 0
        for gross, actual in self.pallets.values_list('in_weight_gross', 'actual_weight'):
            total += gross if gross else (actual or 0)
        return total

    @property
    def total_board_count(self):
        """Sum of every pallet's effective_board_qty (legacy pallets included).
        Iterates .all() so a 'pallets__pallet_mpns' prefetch is reused."""
        return sum(p.effective_board_qty or 0 for p in self.pallets.all())

    @property
    def total_board_qty(self):
        """Same number as total_board_count — kept so existing API readers don't break."""
        return self.total_board_count

    @staticmethod
    def _switch_of(pallets):
        return sorted((p for p in pallets if p.is_switch), key=lambda p: p.pallet_seq)

    def switch_pallets(self):
        """The switch group's pallets in pallet order; [] when the flag is off."""
        return self._switch_of(self.pallets.all()) if self.switch_group else []

    def switch_anchor(self):
        """The pallet that holds the switch group's 清單 (its first switch pallet), or None."""
        ps = self.switch_pallets()
        return ps[0] if ps else None

    def switch_group_problem(self, pallets=None, on=None):
        """Why the switch group would be invalid with `pallets` (the would-be pallet list,
        default the current one) and the flag `on` (default as stored), or None.
        Every switch line sits on the anchor, and the anchor can't move while it holds lines."""
        on = self.switch_group if on is None else on
        if not on:
            return None
        current = list(self.pallets.all())
        would = current if pallets is None else list(pallets)
        group = self._switch_of(would)
        anchor = group[0] if group else None
        label = lambda p: p.licence_number or f'Pallet #{p.pallet_seq}'
        for p in group[1:]:
            if p.pk and _filled_lines(p).exists():
                return (f'{label(p)} already has checklist lines. A switch group keeps its whole 清單 '
                        f'on its first pallet ({label(anchor)}).')
        if self.switch_group:
            old = self._switch_of(current)
            old = old[0] if old else None
            if old is not None and _filled_lines(old).exists() and (anchor is None or anchor.pk != old.pk):
                return (f"{label(old)} holds the switch group's 清單, so it must stay the group's first "
                        f"Network Switch pallet.")
        return None

    def save(self, *args, **kwargs):
        if not self.weight_rule and self.vendor_id:
            self.weight_rule = self.vendor.default_weight_rule
        super().save(*args, **kwargs)


def _filled_lines(pallet):
    """A pallet's checklist lines with anything written on them."""
    return pallet.checklists.exclude(model='', qty=None, chip=None)


class SOPhoto(models.Model):
    so = models.ForeignKey(SO, on_delete=models.CASCADE, related_name='photos')
    image = models.ImageField(upload_to='so_photos/%Y/%m/')
    caption = models.CharField(max_length=200, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'so_photo'
        ordering = ['uploaded_at']

    def __str__(self):
        return f"Photo for {self.so.so_number}"


class Pallet(models.Model):
    # Pallet tare: out_weight_net = out_weight_gross − 75 lb (floored at 0).
    OUT_TARE_LB = 75

    so = models.ForeignKey(SO, on_delete=models.CASCADE, related_name='pallets')
    pallet_seq = models.IntegerField()
    licence_number = models.CharField(max_length=50, blank=True)
    gateload_number = models.CharField(max_length=50, blank=True)
    location = models.CharField(max_length=20, blank=True)
    photo = models.ImageField(upload_to='pallet_photos/%Y/%m/', blank=True, null=True)
    in_weight_gross = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    actual_weight = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    material_type = models.CharField(max_length=100, blank=True)
    qty = models.IntegerField()
    board_qty = models.IntegerField(null=True, blank=True)
    out_weight_gross = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    out_weight_net = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'pallet'
        unique_together = [['so', 'pallet_seq']]
        ordering = ['so', 'pallet_seq']

    def __str__(self):
        return f"{self.so.so_number} - Pallet #{self.pallet_seq}"

    @property
    def is_switch(self):
        """A Network Switch pallet (material type mentions 'switch', any case)."""
        return 'switch' in (self.material_type or '').casefold()

    def compose_barcode(self):
        """The label printed on this pallet: {so}-{licence}-{gateload}, blank segments skipped.

        Single source of truth for the barcode prefix. A box label is exactly this string;
        a checklist label is this string plus '-{n}'.
        """
        segs = [self.so.so_number]
        if self.licence_number:
            segs.append(self.licence_number)
        if self.gateload_number:
            segs.append(self.gateload_number)
        return '-'.join(segs)

    @property
    def effective_board_qty(self):
        """The pallet's board count — the ONE place it is computed.

        With any MPN rows: the sum of their board_qty (blank counts as 0).
        Without: the legacy hand-typed board_qty from before boards were assigned per MPN.
        Iterates .all() so a prefetch of 'pallet_mpns' is reused instead of re-queried.
        """
        rows = list(self.pallet_mpns.all())
        if rows:
            return sum(r.board_qty or 0 for r in rows)
        return self.board_qty

    @property
    def board_qty_is_legacy(self):
        """True when the number shown is the old hand-typed value, not an MPN sum."""
        return self.board_qty is not None and not list(self.pallet_mpns.all())

    def harvested_chip_mpns(self):
        """Normalised part numbers this pallet's checklist lines (by model text) and NG
        records name — the chips actually found on its boards. Cached per instance."""
        cached = getattr(self, '_harvested_chip_mpns', None)
        if cached is None:
            norm = lambda v: (v or '').strip().lower()
            cached = {norm(m) for m in self.checklists.values_list('model', flat=True)}
            cached |= {norm(m) for m in self.chip_ngs.values_list('chip__chip_mpn', flat=True)}
            cached.discard('')
            self._harvested_chip_mpns = cached
        return cached

    @property
    def ng_qty(self):
        """Failed chips on this pallet, all chips together. Reuses a 'chip_ngs' prefetch."""
        return sum(r.qty for r in self.chip_ngs.all())

    def checklist_check(self):
        """Does the checklist agree with the board qty? Checked per chip SLOT.

        Every board yields one chip per slot (times its qty per board), so a slot's checklist
        pieces — good and NG lines alike, matched by part number — should equal
        Σ boards × qty over the pallet's MPNs that have it. Interchangeable alternates (same
        slot_group) are one slot; a part grouped on any of the pallet's MPNs is in that group.

        status: 'none'       no checklist lines, or no boards assigned
                'incomplete' a line still has no model or no qty (labels are printed first)
                'mismatch'   a slot's pieces differ from its boards, or a line names a part
                             that is in none of the pallet's BOMs
                'ok'         otherwise
        A slot with no lines at all is 'absent' (this batch lacks the chip), not a mismatch.
        Variable-qty modules (RAM sticks) have no per-board count: listed, never checked.
        Iterates .all() so prefetches of checklists / pallet_mpns__mpn__chips are reused.
        """
        norm = lambda v: ' '.join((v or '').split()).upper()
        lines = list(self.checklists.all())
        rows = [r for r in self.pallet_mpns.all() if r.mpn_id]

        group_of, module_of, fixed, part_label = {}, set(), set(), {}
        for r in rows:
            for c in r.mpn.chips.all():
                k = norm(c.chip_mpn)
                if not k:
                    continue
                part_label.setdefault(k, ' '.join(c.chip_mpn.split()))
                if c.variable_qty:
                    module_of.add(k)
                else:
                    fixed.add(k)
                    if (c.slot_group or '').strip():
                        group_of.setdefault(k, c.slot_group.strip())
        # A part that is a fixed-count chip on one of the pallet's boards is checked there,
        # even when a catch-all board (DEVICE-MIXED) also lists it as variable-qty.
        module_of -= fixed

        # A part with no slot group whose name IS a slot group (SR3HG grouped 'SLKM8' as
        # SLKM8's alternate, SLKM8 itself ungrouped on an older board) is in that slot.
        group_names = {g.upper(): g for g in group_of.values()}

        # Memory classes that share a board are that board's one memory position: 841631-001-X
        # takes 1G or 2G chips, so its 1G and 2G pieces together equal its boards. Classes are
        # merged only where some board holds both; elsewhere each class is checked on its own.
        from .scan_match import capacity_class
        merged = {}     # class → set of classes it is checked together with
        for r in rows:
            cls = {c.slot_group.strip() for c in r.mpn.chips.all()
                   if not c.variable_qty and capacity_class((c.slot_group or '').strip())}
            for g in list(cls):
                cls |= merged.get(g, set())
            for g in cls:
                merged[g] = cls

        def slot_key(k):
            g = group_of.get(k) or group_names.get(k)
            if g and len(merged.get(g, ())) > 1:
                label = '/'.join(sorted(merged[g], key=lambda x: (len(x), x)))
                return f'g:{label}', label
            return (f'g:{g}', g) if g else (f'm:{k}', part_label[k])

        slots = {}   # key -> {label, expected, actual, parts}
        order = []
        for r in rows:
            per_board = {}
            for c in r.mpn.chips.all():
                k = norm(c.chip_mpn)
                if not k or k in module_of:
                    continue
                key, label = slot_key(k)
                if key not in slots:
                    slots[key] = {'label': label, 'expected': 0, 'actual': 0, 'parts': {}}
                    order.append(key)
                per_board[key] = max(per_board.get(key, 0), c.qty if c.qty is not None else 1)
            for key, q in per_board.items():
                slots[key]['expected'] += (r.board_qty or 0) * q

        modules, unmatched, incomplete = {}, [], False
        for ln in lines:
            k = norm(ln.model)
            if not k or ln.qty is None:
                incomplete = True
                continue
            if k in module_of:
                modules[part_label[k]] = modules.get(part_label[k], 0) + ln.qty
            elif k in part_label:
                s = slots[slot_key(k)[0]]
                s['actual'] += ln.qty
                s['parts'][part_label[k]] = s['parts'].get(part_label[k], 0) + ln.qty
            else:
                unmatched.append({'model': ' '.join(ln.model.split()), 'qty': ln.qty})

        out_slots = []
        for key in order:
            s = slots[key]
            st = 'absent' if not s['parts'] else ('ok' if s['actual'] == s['expected'] else 'mismatch')
            out_slots.append({
                'label': s['label'], 'expected': s['expected'], 'actual': s['actual'],
                'diff': s['actual'] - s['expected'], 'status': st,
                'parts': [{'chip_mpn': m, 'qty': q} for m, q in s['parts'].items()],
            })

        if not lines or not rows:
            status = 'none'
        elif incomplete:
            status = 'incomplete'
        elif unmatched or any(s['status'] == 'mismatch' for s in out_slots):
            status = 'mismatch'
        else:
            status = 'ok'
        return {
            'status': status,
            'slots': out_slots,
            'modules': [{'label': m, 'actual': q} for m, q in modules.items()],
            'unmatched': unmatched,
        }


class PalletPhoto(models.Model):
    pallet = models.ForeignKey(Pallet, on_delete=models.CASCADE, related_name='photos')
    image = models.ImageField(upload_to='pallet_photos/%Y/%m/')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['uploaded_at']

    def __str__(self):
        return f"Photo for Pallet #{self.pallet_id}"


class Box(models.Model):
    """A box sitting on a pallet. Its label is the pallet's label, verbatim.

    A pallet carries one physical barcode; every box on it gets that same barcode, with
    no per-box suffix — what the floor needs on a box is only "which SO, which pallet".
    So a Box row is really a count of how many boxes the pallet holds, plus a per-box note.

    Rows created before 2026-08 carry a legacy '-C{n}' suffix (from when this model was
    called Cargo). Those labels are printed and stuck to physical boxes, so the rows are
    left exactly as they are; only new boxes get the bare pallet barcode. Expect a pallet
    to hold a mix of both.
    """
    pallet = models.ForeignKey(Pallet, on_delete=models.CASCADE, related_name='boxes')
    barcode = models.CharField(
        max_length=200, blank=True, db_index=True,
        help_text="The parent pallet's barcode, copied at creation: "
                  "{so_number}-{licence_number}-{gateload_number}. Not unique — every box "
                  "on a pallet shares it. Legacy rows may still carry a '-C{n}' suffix."
    )
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'box'
        ordering = ['pallet', 'id']

    def __str__(self):
        return self.barcode or f"Box {self.id} (Pallet {self.pallet_id})"

    @staticmethod
    def compose_barcode(pallet):
        """A box label is the pallet label unchanged."""
        return pallet.compose_barcode()


class Checklist(models.Model):
    """One line of the 清單 produced after the boards on a pallet are cut.

    Barcoded '{pallet barcode}-{n}', numbered from 1 across the whole pallet rather than
    per box: once every box on a pallet shares one barcode, "which box did this come from"
    is neither answerable nor needed — SO and pallet are.

    brand / model / qty are optional; a worker may print labels first and fill them in later.
    """
    pallet = models.ForeignKey(Pallet, on_delete=models.CASCADE, related_name='checklists')
    barcode = models.CharField(
        max_length=200, db_index=True,
        help_text="Composed at creation: {pallet barcode}-{n}, n running from 1 within the pallet."
    )
    brand = models.CharField(max_length=100, blank=True)
    model = models.CharField(max_length=100, blank=True)
    qty = models.IntegerField(null=True, blank=True)
    chip = models.ForeignKey(
        'Chip', on_delete=models.PROTECT, null=True, blank=True, related_name='checklists',
        help_text="The chip this line counts. brand/model are copied from it on save; rows "
                  "from before chips were selectable keep free text and a null chip."
    )
    is_ng = models.BooleanField(
        default=False,
        help_text="This line's chips failed the cut (NG). When set, its qty counts as NG for "
                  "its chip; a pallet's per-chip NG (PalletChipNG) is the sum of its NG lines. "
                  "Only meaningful on a line that names a chip."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'checklist'
        unique_together = [['pallet', 'barcode']]
        ordering = ['pallet', 'id']

    def __str__(self):
        return self.barcode

    def save(self, *args, **kwargs):
        if self.pk:
            self.check_sold_stock()
        super().save(*args, **kwargs)

    def sold_qty(self):
        """Chips of this line taken by reserved / shipped bids."""
        if not self.pk:
            return 0
        return self.bid_allocations.aggregate(s=Sum('qty'))['s'] or 0

    def check_sold_stock(self):
        """Raise SoldStockError when the line's new state would undo a bid's allocation:
        flagged NG, switched to another part, or qty below what bids took from it."""
        sold = self.sold_qty()
        if not sold:
            return
        from .scan_match import fuzzy_key
        old = Checklist.objects.select_related('chip').get(pk=self.pk)
        old_key = fuzzy_key(old.chip.chip_mpn) if old.chip_id else ''
        new_key = fuzzy_key(self.chip.chip_mpn) if self.chip_id else ''
        where = f'{sold} chips of {self.barcode} are already in a bid'
        if self.is_ng:
            raise SoldStockError(f'{where}; it cannot be marked NG.')
        if new_key != old_key:
            raise SoldStockError(f'{where}; its chip cannot be changed.')
        if (self.qty or 0) < sold:
            raise SoldStockError(f'{where}; its qty cannot go below {sold}.')

    @staticmethod
    def compose_barcode(pallet, seq):
        return f'{pallet.compose_barcode()}-{seq}'

    @staticmethod
    def next_index(pallet):
        """Next number for a pallet: the largest trailing -{digits} already used, + 1.

        Read off the barcode rather than a stored column so the two can never disagree.
        Splitting on the last hyphen (instead of matching the full pallet prefix) keeps
        this correct even if the pallet's licence or gateload number is edited later.
        """
        mx = 0
        for bc in pallet.checklists.values_list('barcode', flat=True):
            tail = (bc or '').rsplit('-', 1)[-1]
            if tail.isdigit():
                mx = max(mx, int(tail))
        return mx + 1

    @staticmethod
    def chip_allowed(pallet, chip):
        """A line may only name a chip from a board (MPN) assigned to its own pallet."""
        return chip.mpn_id is not None and pallet.pallet_mpns.filter(mpn_id=chip.mpn_id).exists()

    @staticmethod
    def text_from_chip(chip):
        """(brand, model) text written into the row, so label printing, search and exports
        that read the text columns keep working unchanged."""
        return (chip.brand.name if chip.brand_id else ''), (chip.chip_mpn or '')


class MPN(models.Model):
    name = models.CharField(max_length=100, unique=True)
    part_type = models.CharField(max_length=100, blank=True)
    beforecut_weight = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    aftercut_weight = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    chip_qty = models.IntegerField(null=True, blank=True)
    cutboard_cost = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    beforecut_photo = models.ImageField(upload_to='mpn_photos/%Y/%m/', blank=True, null=True)
    aftercut_photo = models.ImageField(upload_to='mpn_photos/%Y/%m/', blank=True, null=True)
    note = models.TextField(blank=True)
    # True once we're done harvesting this part number. Finished MPNs drop out of
    # the Add-board dropdown (every SO), but stay in exports/reports as history.
    is_finished = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        db_table = 'mpn'
        ordering = ['name']

    def __str__(self):
        return self.name

    @classmethod
    def switch_mpn(cls):
        """NETWORK-SWITCH-MIXED, the switch group's board type (created on first use)."""
        return cls.objects.get_or_create(name=SWITCH_MPN_NAME)[0]

    def _slots(self, exclude=()):
        """Group chips into physical board slots (skipping chip ids in `exclude`).

        Chips sharing a non-empty slot_group are interchangeable alternates for the SAME
        slot (e.g. 5 DRAM part numbers that can each fill one socket) and count once. A
        blank slot_group means the chip has a slot to itself.

        Returns {slot_key: qty_per_board}. Alternates take the max, not the sum — only one
        of them is physically present on any given board.

        Variable-qty modules (Chip.variable_qty) are not slots at all: they are priced per
        piece, so they never divide the cut cost or count toward chips per board.
        """
        from .scan_match import capacity_class
        slots = {}
        for c in self.chips.all():
            if c.id in exclude or c.variable_qty:
                continue
            group = (c.slot_group or '').strip()
            # Memory classes on one board (1G or 2G parts in its one memory position) are one slot.
            key = 'mem' if capacity_class(group) else (f'g:{group}' if group else f'c:{c.id}')
            qty = c.qty if c.qty is not None else 1
            slots[key] = max(slots.get(key, 0), qty)
        return slots

    @property
    def slot_count(self):
        """Physical chip slots on one board. The chip-cut cost divisor."""
        return len(self._slots())

    @property
    def chips_per_board(self):
        """Chips harvested from ONE board — the sum of each slot's per-board qty."""
        return sum(self._slots().values())

    def board_total(self, so_id=None):
        """Boards of this MPN across every pallet (optionally one SO). Blank qty = 0."""
        qs = self.pallet_mpns.all()
        if so_id:
            qs = qs.filter(pallet__so_id=so_id)
        return qs.aggregate(t=Sum('board_qty'))['t'] or 0

    def latest_board_added(self, so_id=None):
        """When this MPN was last added to a pallet (optionally within one SO)."""
        from django.db.models import Max
        qs = self.pallet_mpns.all()
        if so_id:
            qs = qs.filter(pallet__so_id=so_id)
        return qs.aggregate(t=Max('created_at'))['t']


class PalletMPN(models.Model):
    """Which board types (MPNs) sit on a pallet, and how many of each.

    Replaces barcode-scanned Board rows. One row per (pallet, MPN), so the same MPN on
    several pallets keeps a separate count per pallet. Its board_qty values are what
    Pallet.effective_board_qty sums.
    """
    pallet = models.ForeignKey(Pallet, on_delete=models.CASCADE, related_name='pallet_mpns')
    mpn = models.ForeignKey(MPN, on_delete=models.PROTECT, related_name='pallet_mpns')
    board_qty = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'pallet_mpn'
        unique_together = [('pallet', 'mpn')]
        ordering = ['pallet', 'mpn__name']

    def __str__(self):
        return f"{self.pallet} · {self.mpn} ×{self.board_qty}"

    def checklist_use_count(self):
        """Checklist lines on this pallet that name a chip of this MPN."""
        return Checklist.objects.filter(pallet_id=self.pallet_id, chip__mpn_id=self.mpn_id).count()

    def present_chip_ids(self):
        """BOM chips of this MPN that the pallet's checklist / NG actually name (matched by
        part number, so another board's copy of the same part and free-text lines count).
        A batch of boards can lack some of the MPN's chips; this is how that shows up."""
        found = self.pallet.harvested_chip_mpns()
        return {c.id for c in self.mpn.chips.all() if (c.chip_mpn or '').strip().lower() in found}

    @property
    def chips_per_board(self):
        """Chips on ONE board of this pallet's batch — only the chips its checklist names."""
        present = self.present_chip_ids()
        return sum(self.mpn._slots(exclude={c.id for c in self.mpn.chips.all()} - present).values())

    def ng_use_count(self):
        """NG records on this pallet for chips of this MPN."""
        return PalletChipNG.objects.filter(pallet_id=self.pallet_id, chip__mpn_id=self.mpn_id).count()


class ChipBrand(models.Model):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        db_table = 'chip_brand'
        ordering = ['name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Checklist lines that picked a chip of this brand carry its name as text.
        Checklist.objects.filter(chip__brand=self).update(brand=self.name)


class Chip(models.Model):
    PROCESSED_TYPE_CHOICES = [
        ('harvested', 'Harvested'),
        ('tested & reballed', 'Tested & Reballed'),
    ]
    PACKAGING_TYPE_CHOICES = [
        ('tray', 'Tray'),
        ('reel', 'Reel'),
        ('bag', 'Bag'),
    ]
    ITEM_GROUP_CHOICES = [
        ('Controller', 'Controller'),
        ('Memory', 'Memory'),
        ('FPGA', 'FPGA'),
        ('Capacitor', 'Capacitor'),
    ]

    mpn = models.ForeignKey(MPN, on_delete=models.CASCADE, null=True, blank=True, related_name='chips')
    brand = models.ForeignKey(
        ChipBrand, on_delete=models.PROTECT, null=True, blank=True
    )
    chip_mpn = models.CharField(max_length=100, blank=True)
    chip_type = models.CharField(max_length=100, blank=True)
    chip_photo = models.ImageField(upload_to='chip_photos/%Y/%m/', blank=True, null=True)
    qty = models.IntegerField(
        null=True, blank=True, default=1,
        help_text="Quantity of this chip on ONE board (BOM qty, normally 1). "
                  "Blank = not yet known. Harvested totals are always derived, never stored here."
    )
    slot_group = models.CharField(
        max_length=50, blank=True,
        help_text="Chips sharing a slot_group occupy the SAME physical board slot and are "
                  "interchangeable alternates (e.g. 'MEM' for a DRAM slot any of 5 part "
                  "numbers can fill). Blank = the chip is its own slot. Reuse the same "
                  "string across MPNs — exports union a group SO-wide."
    )
    item_group = models.CharField(max_length=20, choices=ITEM_GROUP_CHOICES, blank=True)
    variable_qty = models.BooleanField(
        default=False,
        help_text="A plug-in module (e.g. a RAM stick) whose count per board varies (0, 1, 2...). "
                  "Not a cut slot: it is billed per piece at chip_cost, from the checklist qty."
    )
    cut_fail = models.IntegerField(null=True, blank=True)
    # Per-piece cost of a variable-qty module (unused for ordinary chips, whose cost is the
    # board's cut cost split across its slots).
    chip_cost = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    description = models.TextField(blank=True)
    processed_type = models.CharField(max_length=50, choices=PROCESSED_TYPE_CHOICES, default='harvested')
    packaging_type = models.CharField(max_length=50, choices=PACKAGING_TYPE_CHOICES, default='tray')

    class Meta:
        db_table = 'chip'
        indexes = [models.Index(fields=['mpn', 'brand'])]
        # Insertion order, not brand order: slash-join order within a slot follows it.
        ordering = ['mpn', 'id']

    def __str__(self):
        return f"{self.brand} x{self.qty}" if self.brand else f"Chip x{self.qty}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Keep the brand/model text of checklist lines that picked this chip in step with
        # it (Checklist.text_from_chip); free-text lines have no chip and are untouched.
        brand, model = Checklist.text_from_chip(self)
        self.checklists.update(brand=brand, model=model)


class PalletChipContainer(models.Model):
    pallet = models.ForeignKey('Pallet', on_delete=models.CASCADE, related_name='chip_containers')
    chip = models.ForeignKey('Chip', on_delete=models.CASCADE, related_name='pallet_containers')
    container_uid = models.CharField(max_length=50, blank=True)
    actual_qty = models.IntegerField(null=True, blank=True)

    class Meta:
        db_table = 'pallet_chip_container'
        unique_together = [('pallet', 'chip')]
        ordering = ['chip__chip_mpn']

    def __str__(self):
        return f"{self.pallet} - {self.chip} → {self.container_uid}"


class PalletChipNG(models.Model):
    """Chips that failed the cut on a pallet, counted per chip.

    Exported to the Inventory sheet as Container UID "NG" rows, which drive the
    Processing chips "Chips failed" / failure-rate formulas. The chip must belong to an
    MPN on the pallet (same rule as Checklist.chip_allowed). A qty of 0 is not stored.
    """
    pallet = models.ForeignKey(Pallet, on_delete=models.CASCADE, related_name='chip_ngs')
    chip = models.ForeignKey('Chip', on_delete=models.PROTECT, related_name='pallet_ngs')
    qty = models.PositiveIntegerField()

    class Meta:
        db_table = 'pallet_chip_ng'
        unique_together = [('pallet', 'chip')]
        ordering = ['pallet', 'chip__mpn__name', 'chip_id']

    def __str__(self):
        return f"{self.pallet} · NG {self.chip.chip_mpn} ×{self.qty}"

    @staticmethod
    def recompute(pallet, chip):
        """Rebuild this (pallet, chip)'s NG count from the pallet's NG checklist lines.

        Checklist lines own NG: a line flagged is_ng contributes its qty. The sum is cached
        here so the pallet table, the Inventory export and the read-only NG views all keep
        reading one number. A zero sum deletes the row (0 is never stored). A None chip (a
        free-text line with no chip) has no per-chip target and is a no-op."""
        if chip is None:
            return
        total = pallet.checklists.filter(is_ng=True, chip=chip).aggregate(s=Sum('qty'))['s'] or 0
        if total > 0:
            PalletChipNG.objects.update_or_create(pallet=pallet, chip=chip, defaults={'qty': total})
        else:
            PalletChipNG.objects.filter(pallet=pallet, chip=chip).delete()


class ChecklistScan(models.Model):
    """One uploaded photo of a pallet's handwritten 清單, and what became of it.

    Flow: the photo is read by the model in the background (`processing`) into a raw
    `transcription`; the server turns that into a `draft` against the pallet's current
    state (`ready`); the owner reviews, edits and confirms (`confirmed`, with what was
    confirmed in `confirmed` and what was written in `result`) or discards it. Nothing
    in Pallet / PalletMPN / MPN / Chip / Checklist changes before confirm. Photo, raw
    reading and confirmed result are all kept: the differences are what the reader
    learns from (ChecklistCorrection), and every confirmed scan is a future eval case.
    """
    STATUS_CHOICES = [
        ('processing', 'Processing'),
        ('ready', 'Ready for review'),
        ('failed', 'Failed'),
        ('confirmed', 'Confirmed'),
        ('discarded', 'Discarded'),
    ]
    # A scan still 'processing' after this long lost its read (restart, analyzer down, callback
    # lost) and may be retried. A normal read takes under a minute; the office image-analyzer
    # may queue a batch for up to 30 min (GPU busy) before it gives up.
    STALE_AFTER = timedelta(minutes=35)

    so = models.ForeignKey(SO, on_delete=models.CASCADE, related_name='checklist_scans')
    pallet = models.ForeignKey(Pallet, on_delete=models.SET_NULL, null=True, blank=True,
                               related_name='checklist_scans',
                               help_text='Null until the sheet is matched to a pallet.')
    image = models.ImageField(upload_to='checklist_scans/%Y/%m/')
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='processing', db_index=True)
    transcription = models.JSONField(null=True, blank=True, help_text="The model's raw reading.")
    draft = models.JSONField(null=True, blank=True, help_text='Server-built draft shown for review.')
    confirmed = models.JSONField(null=True, blank=True, help_text='The draft as the owner confirmed it.')
    result = models.JSONField(null=True, blank=True, help_text='What the confirm wrote.')
    error = models.TextField(blank=True)
    model = models.CharField(max_length=64, blank=True)
    input_tokens = models.IntegerField(default=0)
    output_tokens = models.IntegerField(default=0)
    cache_read_tokens = models.IntegerField(default=0)
    cache_write_tokens = models.IntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    attempts = models.IntegerField(default=0)
    processing_started_at = models.DateTimeField(null=True, blank=True)
    uploaded_by = models.ForeignKey('account.CustomUser', on_delete=models.SET_NULL,
                                    null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'checklist_scan'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"Checklist scan {self.id} ({self.so.so_number}, {self.status})"

    @property
    def is_stale(self):
        return (self.status == 'processing' and self.processing_started_at is not None
                and timezone.now() - self.processing_started_at > self.STALE_AFTER)


class ChecklistCorrection(models.Model):
    """Owner-confirmed meaning of something written on a sheet: the reader's experience.

    Recorded on confirm for every field the owner changed from the draft, and used twice:
    put into the model's prompt ("S2km8 has meant SLKM8"), and checked by the server's
    matching before any fuzzy match. Keyed on the handwriting-tolerant fuzzy key of the raw
    text, so 'D9SFT' and 'D95FT' are one entry.
    """
    KIND_CHOICES = [
        ('mpn_name', 'MPN name'),
        ('chip_model', 'Chip part number'),
        ('capacity_class', 'Memory capacity class'),
        ('brand_abbrev', 'Brand abbreviation'),
    ]
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    raw_text = models.CharField(max_length=200)
    raw_key = models.CharField(max_length=200, db_index=True)
    resolved = models.CharField(max_length=200)
    count = models.IntegerField(default=1)
    last_seen = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'checklist_correction'
        unique_together = [('kind', 'raw_key')]
        ordering = ['kind', 'raw_key']

    def __str__(self):
        return f"{self.kind}: {self.raw_text} → {self.resolved} (×{self.count})"

    @staticmethod
    def key(kind, text):
        from .scan_match import fuzzy_key, mpn_key
        return mpn_key(text) if kind == 'mpn_name' else fuzzy_key(text)

    @classmethod
    def lookup(cls, kind, text):
        k = cls.key(kind, text)
        if not k:
            return None
        return cls.objects.filter(kind=kind, raw_key=k).values_list('resolved', flat=True).first()

    @classmethod
    def record(cls, kind, raw, resolved):
        k = cls.key(kind, raw)
        if not k or not (resolved or '').strip():
            return None
        obj, created = cls.objects.get_or_create(
            kind=kind, raw_key=k, defaults={'raw_text': raw.strip()[:200], 'resolved': resolved.strip()[:200]})
        # What it was before this call (None = created now), so a confirm can be undone.
        obj.prev = None if created else {'count': obj.count, 'resolved': obj.resolved, 'raw_text': obj.raw_text}
        if not created:
            obj.count += 1
            obj.resolved = resolved.strip()[:200]
            obj.raw_text = raw.strip()[:200]
            obj.save()
        return obj


class Bid(models.Model):
    """One buyer bid: harvested chips MSFT sold (Paul's "chips sold in the <month> bid" e-mail).

    Flow: a screenshot of the e-mail's table is read by the office image-analyzer
    (`processing`) into a raw `transcription`; the server builds a `draft` — each line matched
    to one of our parts with a first-in-first-out choice of checklist containers to take it
    from (`ready`). The owner reviews and confirms: BidLine / BidAllocation rows are written
    and the chips leave the available stock at once (`reserved`), no PO needed. `shipped` is
    recorded when the buyer picks up. Unreserving deletes the allocations (stock comes back)
    and returns the bid to `ready`. A bid can also be started by hand (no image).

    Stock is never stored: a checklist line's available qty is its qty minus its allocations
    (product.bids). Spec: docs/superpowers/specs/2026-12-01-bid-inventory-design.md.
    """
    STATUS_CHOICES = [
        ('processing', 'Reading'),
        ('ready', 'To review'),
        ('failed', 'Failed'),
        ('reserved', 'Reserved'),
        ('shipped', 'Shipped'),
        ('discarded', 'Discarded'),
    ]
    STALE_AFTER = timedelta(minutes=35)        # same as ChecklistScan (the analyzer's queue limit)

    name = models.CharField(max_length=200, blank=True)
    bid_date = models.DateField(null=True, blank=True)
    buyer = models.CharField(max_length=200, blank=True)
    po_number = models.CharField(max_length=100, blank=True)
    note = models.TextField(blank=True)
    image = models.ImageField(upload_to='bid_scans/%Y/%m/', blank=True, null=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='processing', db_index=True)
    transcription = models.JSONField(null=True, blank=True, help_text="The model's raw reading.")
    draft = models.JSONField(null=True, blank=True, help_text='Lines + allocations under review.')
    error = models.TextField(blank=True)
    log = models.JSONField(default=list, blank=True,
                           help_text='Processing log [{at, level, msg}] shown on the bid page (bid_scan.add_log).')
    snapshot = models.JSONField(null=True, blank=True,
                                help_text='Stock of every part before / removed / after, frozen at confirm '
                                          '(bids.snapshot); the bid summary Excel is built from it.')
    model = models.CharField(max_length=64, blank=True)
    attempts = models.IntegerField(default=0)
    processing_started_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey('account.CustomUser', on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    reserved_at = models.DateTimeField(null=True, blank=True)
    shipped_date = models.DateField(null=True, blank=True)

    class Meta:
        db_table = 'bid'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"Bid {self.id} {self.name} ({self.status})"

    @property
    def is_stale(self):
        return (self.status == 'processing' and self.processing_started_at is not None
                and timezone.now() - self.processing_started_at > self.STALE_AFTER)


class BidLine(models.Model):
    """One confirmed line of a bid, as the buyer wrote it, and the part it was matched to.
    `part_key` is scan_match.fuzzy_key of our Chip.chip_mpn (stock is grouped on it)."""
    bid = models.ForeignKey(Bid, on_delete=models.CASCADE, related_name='lines')
    line_number = models.IntegerField(null=True, blank=True)
    mpn_text = models.CharField(max_length=200)
    description = models.CharField(max_length=500, blank=True)
    manufacturer = models.CharField(max_length=100, blank=True)
    item_group = models.CharField(max_length=100, blank=True)
    qty = models.PositiveIntegerField()
    part_key = models.CharField(max_length=100, db_index=True)
    part = models.CharField(max_length=100, help_text='Our chip part number it was matched to.')

    class Meta:
        db_table = 'bid_line'
        ordering = ['bid', 'line_number', 'id']

    def __str__(self):
        return f"{self.bid_id} · {self.line_number} {self.mpn_text} ×{self.qty}"


class BidAllocation(models.Model):
    """Chips a bid line takes from one checklist container (a Checklist line). The checklist
    line can't be deleted, made NG, switched to another part, or lowered below what is
    allocated from it while this exists (Checklist.save, PROTECT)."""
    line = models.ForeignKey(BidLine, on_delete=models.CASCADE, related_name='allocations')
    checklist = models.ForeignKey('Checklist', on_delete=models.PROTECT, related_name='bid_allocations')
    qty = models.PositiveIntegerField()

    class Meta:
        db_table = 'bid_allocation'
        unique_together = [('line', 'checklist')]
        ordering = ['line', 'id']


class BidPartAlias(models.Model):
    """The buyer's spelling of a part → ours, learned when the owner picks the match by hand
    (e.g. a part number the e-mail writes with a suffix we don't use)."""
    text_key = models.CharField(max_length=100, unique=True, help_text='fuzzy_key of the buyer text')
    text = models.CharField(max_length=200)
    part_key = models.CharField(max_length=100)
    part = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'bid_part_alias'

    def __str__(self):
        return f"{self.text} → {self.part}"


class MPNReportConfig(models.Model):
    """Singleton — only one row ever exists (id=1). Use get_config() to access."""
    recipient         = models.TextField(blank=True)  # comma-separated emails
    cc                = models.TextField(blank=True)   # comma-separated emails
    auto_send_enabled = models.BooleanField(default=True)
    send_time         = models.TimeField(default='19:00')  # local time HH:MM
    updated_at        = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mpn_report_config'

    def __str__(self):
        return f"MPNReportConfig → {self.recipient} (auto={'on' if self.auto_send_enabled else 'off'})"

    @classmethod
    def get_config(cls):
        obj, _ = cls.objects.get_or_create(id=1)
        return obj


class MPNReportEmail(models.Model):
    STATUS_CHOICES = [('ok', 'Sent successfully'), ('error', 'Send failed')]
    sent_at      = models.DateTimeField(auto_now_add=True)
    sent_to      = models.TextField()
    cc           = models.TextField(blank=True)
    status       = models.CharField(max_length=10, choices=STATUS_CHOICES)
    error        = models.TextField(blank=True)
    triggered_by = models.CharField(max_length=20, default='cron')

    class Meta:
        db_table = 'mpn_report_email'
        ordering = ['-sent_at']

    def __str__(self):
        return f"{self.sent_at:%Y-%m-%d %H:%M} → {self.sent_to} [{self.status}]"


# ═══════════════════════════════════════════════════════════════════════════
# Microsoft Recycling API — Buyback reporting (Credit Details / PO Document / PNR)
#
# We PUSH JSON to Microsoft's Recycling API. Non-secret connection config +
# secrets live in .env (settings.MSFT_API); this DB config is only a UI toggle.
# Reports are: Credit Details → PO Document → Payment Notifications, linked by
# supplierPoNumber.
# ═══════════════════════════════════════════════════════════════════════════

# Allowed supplierUnitType values for Buyback Credit Details.
# Per Microsoft (Karanvir, 2026-08-10) the canonical enum is:
#   Server, Drive, Monitor, Memory, Network Module, Mix, Bulk, Cables, Other.
# AST1050 (Aspeed data-mgmt chip) -> 'Other'. 'CPU' is NOT canonical but has been
# tolerated in practice, so we keep it TEMPORARILY for FPGA (EP4CE15F23C9LN) and
# Intel PCH (SLKM8) until Varun/Amit confirm the accepted enum for this Special
# Project (strict conformance would map those to 'Other' too). Chip-relevant
# values first for the dropdown.
MSFT_BUYBACK_UNIT_TYPES = [
    'Memory', 'CPU', 'Other',
    'Server', 'Drive', 'Monitor', 'Network Module', 'Mix', 'Bulk', 'Cables',
]

# The three Buyback report types (used as MsftApiLog.report_type + endpoint sub-path).
MSFT_REPORT_CHOICES = [
    ('credit', 'Credit Details'),
    ('podoc',  'PO Document'),
    ('pnr',    'Payment Notifications'),
]


class MsftApiConfig(models.Model):
    """Singleton (id=1) — UI-editable master toggle. Connection creds are in .env."""
    enabled     = models.BooleanField(default=True)
    default_job_status   = models.CharField(max_length=20, default='ACTIVE')
    default_po_currency  = models.CharField(max_length=10, default='USD')
    default_billing_country = models.CharField(max_length=2, default='US')
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'msft_api_config'

    def __str__(self):
        return f"MsftApiConfig (enabled={self.enabled})"

    @classmethod
    def get_config(cls):
        obj, _ = cls.objects.get_or_create(id=1)
        return obj


class MsftCompanyCode(models.Model):
    """Master data seeded from 'Company Code Master.xlsx' (code → country)."""
    code    = models.CharField(max_length=20, unique=True, db_index=True)
    country = models.CharField(max_length=100, blank=True)

    class Meta:
        db_table = 'msft_company_code'
        ordering = ['code']

    def __str__(self):
        return f"{self.code} — {self.country}"


class MsftUnitType(models.Model):
    """Master data seeded from 'Unit Type Master.xlsx' — the 38 accepted unit types."""
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        db_table = 'msft_unit_type'
        ordering = ['name']

    def __str__(self):
        return self.name


class MsftUnitTypeMap(models.Model):
    """Maps our internal chip/part category (e.g. Chip.item_group, MPN.part_type)
    to an accepted Microsoft unit type. For Buyback the target must be Memory/CPU."""
    source_value = models.CharField(max_length=100, unique=True, db_index=True)
    unit_type    = models.CharField(max_length=100)

    class Meta:
        db_table = 'msft_unit_type_map'
        ordering = ['source_value']

    def __str__(self):
        return f"{self.source_value} → {self.unit_type}"


class MsftJobInfo(models.Model):
    """MSFT Buyback job-level fields for one SO (only MSFT SOs get a row)."""
    so                 = models.OneToOneField(SO, on_delete=models.CASCADE, related_name='msft_job')
    supplier_job_type  = models.CharField(max_length=50, default='Buyback')
    ms_company_code    = models.CharField(max_length=20, blank=True)
    supplier_po_number = models.CharField(max_length=100, blank=True)
    supplier_po_currency = models.CharField(max_length=10, default='USD')
    billing_country    = models.CharField(max_length=2, default='US')
    job_status         = models.CharField(max_length=20, default='ACTIVE')
    # PO Document (P2): the supplier PO PDF, base64-encoded into fileContent at push time.
    po_document        = models.FileField(upload_to='msft_po/%Y/%m/', blank=True, null=True)
    updated_at         = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'msft_job_info'

    def __str__(self):
        return f"MSFT Job for {self.so.so_number}"


class MsftCreditUnit(models.Model):
    """One sold-unit line for a Buyback Credit Details report. Manually entered /
    source-decoupled (may come from harvested chips, the Toyo Data Capture Excel,
    or hand entry). For Buyback, unit_type must be 'Memory' or 'CPU'."""
    so                 = models.ForeignKey(SO, on_delete=models.CASCADE, related_name='msft_credit_units')
    supplier_unit_id   = models.CharField(max_length=100)
    unit_type          = models.CharField(max_length=100, blank=True)   # MSFT_BUYBACK_UNIT_TYPES (validated)
    date_sold          = models.DateField(null=True, blank=True)
    sale_price         = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    supplier_commission = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    ms_revenue_share   = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    supplier_po_number = models.CharField(max_length=100, blank=True)
    quantity           = models.IntegerField(default=1)
    created_at         = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'msft_credit_unit'
        ordering = ['id']

    def __str__(self):
        return f"{self.supplier_unit_id} ({self.unit_type})"


class MsftPaymentNotice(models.Model):
    """One payment-notification line (PNR) for a Buyback job, keyed by supplier PO."""
    so                 = models.ForeignKey(SO, on_delete=models.CASCADE, related_name='msft_payment_notices')
    supplier_po_number = models.CharField(max_length=100)
    supplier_po_currency = models.CharField(max_length=10, default='USD')
    ms_invoice_number  = models.CharField(max_length=100, blank=True)
    payment_date       = models.DateField(null=True, blank=True)
    payment_amount     = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    payment_amount_usd = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    created_at         = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'msft_payment_notice'
        ordering = ['id']

    def __str__(self):
        return f"PNR {self.supplier_po_number} / {self.ms_invoice_number}"


class MsftApiLog(models.Model):
    """Audit log of every push (dry-run or live) to the Microsoft Recycling API."""
    STATUS_CHOICES = [('ok', 'Success'), ('error', 'Error'), ('dryrun', 'Dry run')]

    so                 = models.ForeignKey(SO, on_delete=models.SET_NULL, null=True, blank=True, related_name='msft_logs')
    report_type        = models.CharField(max_length=20, choices=MSFT_REPORT_CHOICES)
    supplier_po_number = models.CharField(max_length=100, blank=True)
    correlation_id     = models.CharField(max_length=64, blank=True)
    endpoint           = models.CharField(max_length=300, blank=True)
    http_status        = models.IntegerField(null=True, blank=True)
    request_payload    = models.JSONField(null=True, blank=True)
    response           = models.JSONField(null=True, blank=True)
    success_count      = models.IntegerField(default=0)
    error_count        = models.IntegerField(default=0)
    status             = models.CharField(max_length=10, choices=STATUS_CHOICES)
    error              = models.TextField(blank=True)
    created_at         = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'msft_api_log'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.report_type} [{self.status}]"
