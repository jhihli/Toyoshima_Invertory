"""Bids: screenshot reading (faked — no model call), matching, FIFO stock, confirm / release /
ship, and the guards that keep sold containers intact."""
import hashlib
import hmac
import json
import shutil
import tempfile
import time
from datetime import date
from unittest import mock

from django.test import TestCase, override_settings

from product import bid_reader, bids
from product.models import (
    SO, Bid, BidAllocation, BidPartAlias, Checklist, Chip, ChipBrand, MPN, Pallet, PalletMPN, Vendor,
)
from product.tests_scan import api_client
from product.tests_scan_api import jpeg

MEDIA = tempfile.mkdtemp(prefix='bid-tests-')
SECRET = 'hmac-test'
CALLBACK = '/product/checklist-scans/analyzer-callback/'

STRIP2 = """200 | SLKM8 | 1,517 | Intel | Chipset | Intel C612 PCH
201 | K4B1G1646G-BCH9 | 822 | Samsung | DRAM | Samsung 1Gb DDR3
202 | D9SFT | 631 | Micron | DRAM | Micron 1Gb DDR3L"""
STRIP3 = """202 | D9SFT | 631 | Micron | DRAM | Micron 1Gb DDR3L
203 | EP4CE15F23C9LN | 625 | Altera | FPGA | Altera Cyclone IV E
210 | NT5CB64M16FP-DH | 50 | Nanya | DRAM | Nanya 1Gb DDR3
TOTAL | 3,645"""


class ReaderTests(TestCase):
    def test_strips_overlap_and_cover_the_image(self):
        boxes = bid_reader.strip_boxes(1536, 932)
        self.assertEqual(boxes[0][0], 0)
        self.assertEqual(boxes[-1][1], 932)
        for (t1, b1), (t2, b2) in zip(boxes, boxes[1:]):
            self.assertLess(t2, b1)          # overlap: every row lies whole in some strip
        self.assertEqual(bid_reader.strip_boxes(1300, 300), [(0, 300)])

    def test_merge_dedupes_on_line_number_and_reads_total(self):
        tr = bid_reader.merge_strips({'strip1': 'NONE', 'strip2': STRIP2, 'strip3': STRIP3})
        self.assertEqual([l['line_number'] for l in tr['lines']], [200, 201, 202, 203, 210])
        self.assertEqual(tr['lines'][0]['qty'], 1517)
        self.assertEqual(tr['total'], 3645)
        self.assertEqual(tr['conflicts'], [])

    def test_disagreeing_strips_are_recorded(self):
        tr = bid_reader.merge_strips({'strip1': '207 | THGBMFG6C1LBAIL | 299 | Toshiba | eMMC | x',
                                      'strip2': '207 | THGBMF6C1LBAIL | 299 | Toshiba | eMMC | x'})
        self.assertEqual(tr['lines'][0]['mpn'], 'THGBMFG6C1LBAIL')
        self.assertEqual(tr['conflicts'][0]['values'], ['THGBMFG6C1LBAIL', 'THGBMF6C1LBAIL'])

    def test_header_and_markdown_rows_are_skipped(self):
        rows, total = bid_reader.parse_strip(
            '| LINE NUMBER | MPN | QUANTITY |\n| 200 | SLKM8 | 1,517 | Intel | Chipset | d |\nTOTAL | 5,876')
        self.assertEqual([(r['line_number'], r['mpn'], r['qty']) for r in rows], [(200, 'SLKM8', 1517)])
        self.assertEqual(total, 5876)


class StockFixture(TestCase):
    """Two orders (older S05, newer S06) holding SLKM8, EP4CE1SF23C9LN (sic) and NT5CB64M16FP."""

    def setUp(self):
        v = Vendor.objects.create(name='MSFT')
        self.old = SO.objects.create(so_number='S05-000617', vendor=v, inbound_date=date(2026, 9, 3))
        self.new = SO.objects.create(so_number='S06-000954', vendor=v, inbound_date=date(2026, 10, 1))
        altera = ChipBrand.objects.create(name='Altera')
        m1, m2 = MPN.objects.create(name='SP#841631-001'), MPN.objects.create(name='SP#789124-001')
        self.slkm8 = Chip.objects.create(mpn=m1, chip_mpn='SLKM8', item_group='Controller', description='PCH')
        Chip.objects.create(mpn=m2, chip_mpn='SLKM8')               # same part on another board
        self.fpga = Chip.objects.create(mpn=m1, chip_mpn='EP4CE1SF23C9LN', brand=altera, item_group='FPGA')
        self.nanya = Chip.objects.create(mpn=m1, chip_mpn='NT5CB64M16FP', item_group='Memory')
        self.p_old = self._pallet(self.old, 1, m1)
        self.p_new = self._pallet(self.new, 1, m1)
        self.c = {}
        self.c['old_slkm8'] = self._line(self.p_old, 1, self.slkm8, 300)
        self.c['old_fpga'] = self._line(self.p_old, 2, self.fpga, 100)
        self.c['old_ng'] = self._line(self.p_old, 3, self.slkm8, 50, is_ng=True)
        self.c['new_slkm8'] = self._line(self.p_new, 1, self.slkm8, 400)
        self.c['new_nanya'] = self._line(self.p_new, 2, self.nanya, 40)

    def _pallet(self, so, seq, mpn):
        p = Pallet.objects.create(so=so, pallet_seq=seq, licence_number=f'LP{so.id}{seq}', qty=1)
        PalletMPN.objects.create(pallet=p, mpn=mpn, board_qty=10)
        return p

    def _line(self, pallet, n, chip, qty, is_ng=False):
        return Checklist.objects.create(pallet=pallet, barcode=f'{pallet.compose_barcode()}-{n}',
                                        chip=chip, qty=qty, is_ng=is_ng, model=chip.chip_mpn)

    def draft(self, *lines, total=None):
        return bids.normalize({'total': total, 'lines': [
            {'line_number': n, 'mpn_text': t, 'qty': q} for n, t, q in lines]})

    def make_bid(self, draft):
        return Bid.objects.create(name='Nov', status='ready', draft=draft)


class StockTests(StockFixture):
    def test_stock_groups_parts_across_boards_and_skips_ng(self):
        rows = {r['part']: r for r in bids.summary()}
        self.assertEqual(rows['SLKM8']['harvested'], 700)          # NG line excluded
        self.assertEqual(rows['SLKM8']['available'], 700)
        self.assertEqual([s['so_number'] for s in rows['SLKM8']['sos']], ['S05-000617', 'S06-000954'])
        self.assertEqual(rows['SLKM8']['item_group'], 'Controller')

    def test_matching_folds_s5_and_suffixes(self):
        parts = bids.stock()
        self.assertEqual(bids.resolve('EP4CE15F23C9LN', parts)[:2], (bids.fuzzy_key('EP4CE1SF23C9LN'), 'exact'))
        self.assertEqual(bids.resolve('NT5CB64M16FP-DH', parts)[1], 'prefix')
        self.assertEqual(bids.resolve('SLKM9', parts)[1], 'none')
        BidPartAlias.objects.create(text_key=bids.fuzzy_key('RAM-8G'), text='RAM-8G',
                                    part_key=bids.fuzzy_key('SLKM8'), part='SLKM8')
        self.assertEqual(bids.resolve('RAM-8G', parts)[1], 'alias')

    def test_fifo_takes_oldest_order_first_and_splits(self):
        d = self.draft((200, 'SLKM8', 350))
        self.assertEqual(d['lines'][0]['allocations'], [
            {'checklist_id': self.c['old_slkm8'].id, 'qty': 300},
            {'checklist_id': self.c['new_slkm8'].id, 'qty': 50}])
        self.assertEqual(bids.check(d)['errors'], [])

    def _redo(self, d, **line):
        d['lines'][0].update(line)
        return bids.normalize(d)

    def test_preferred_so_first_then_fifo(self):
        d = self._redo(self.draft((1, 'SLKM8', 450)), prefer_so='S06-000954')
        self.assertEqual(d['lines'][0]['allocations'], [
            {'checklist_id': self.c['new_slkm8'].id, 'qty': 400},
            {'checklist_id': self.c['old_slkm8'].id, 'qty': 50}])
        self.assertEqual(d['lines'][0]['alloc_mode'], 'auto')

    def test_pins_are_kept_and_the_rest_is_filled(self):
        old, new = self.c['old_slkm8'].id, self.c['new_slkm8'].id
        d = self._redo(self.draft((1, 'SLKM8', 350)), pins=[{'checklist_id': new, 'qty': 100}])
        self.assertEqual(d['lines'][0]['allocations'], [{'checklist_id': new, 'qty': 100},
                                                        {'checklist_id': old, 'qty': 250}])
        self.assertEqual(d['lines'][0]['alloc_mode'], 'manual')
        self.assertEqual(bids.check(d)['errors'], [])
        # 0 = never take from that container; the rest comes from elsewhere.
        d = self._redo(self.draft((1, 'SLKM8', 350)), pins=[{'checklist_id': old, 'qty': 0}])
        self.assertEqual(d['lines'][0]['allocations'], [{'checklist_id': new, 'qty': 350}])
        # A pin larger than the container is clipped.
        d = self._redo(self.draft((1, 'SLKM8', 350)), pins=[{'checklist_id': old, 'qty': 999}])
        self.assertEqual(d['lines'][0]['allocations'], [{'checklist_id': old, 'qty': 300},
                                                        {'checklist_id': new, 'qty': 50}])

    def test_draft_pick_list_reserves_nothing(self):
        d = self.draft((1, 'SLKM8', 350), (2, 'EP4CE15F23C9LN', 60))
        rows = bids.draft_pick_list(d)
        self.assertEqual([(r['so_number'], r['part'], r['take'], r['left']) for r in rows], [
            ('S05-000617', 'SLKM8', 300, 0), ('S05-000617', 'EP4CE1SF23C9LN', 60, 40),
            ('S06-000954', 'SLKM8', 50, 350)])
        self.assertEqual(BidAllocation.objects.count(), 0)
        self.assertEqual({r['part']: r['available'] for r in bids.summary()}['SLKM8'], 700)

    def test_sheet_says_which_so_and_before_after(self):
        d = self.draft((1, 'SLKM8', 350), (2, 'NT5CB64M16FP-DH', 10))
        sheet = bids.draft_sheet(d, bids.stock())
        slkm8, nanya = sheet
        self.assertEqual([(g['so_number'], g['take'], g['so_before'], g['so_after']) for g in slkm8['groups']],
                         [('S05-000617', 300, 300, 0), ('S06-000954', 50, 400, 350)])
        self.assertEqual(slkm8['groups'][0]['pallets'], [{'seq': 1, 'label': self.p_old.licence_number}])
        self.assertEqual((slkm8['take'], slkm8['total_before'], slkm8['total_after']), (350, 700, 350))
        self.assertTrue(nanya['yellow'])
        # Confirmed: the same numbers, frozen — a later bid doesn't change them.
        b = self.make_bid(d)
        bids.confirm(b, d)
        later = self.make_bid(self.draft((1, 'SLKM8', 100)))
        bids.confirm(later, later.draft)
        b.refresh_from_db()
        self.assertEqual(bids.bid_sheet(b)[0]['groups'], slkm8['groups'])
        self.assertEqual(bids.bid_sheet(b)[0]['total_after'], 350)

    def test_drafts_saved_before_pins_still_load(self):
        old = self.c['old_slkm8'].id
        d = bids.normalize({'lines': [{'mpn_text': 'SLKM8', 'qty': 20, 'alloc_mode': 'manual',
                                       'allocations': [{'checklist_id': old, 'qty': 20}]}]})
        self.assertEqual(d['lines'][0]['pins'], [{'checklist_id': old, 'qty': 20}])

    def test_shortage_and_total_mismatch_block(self):
        d = self.draft((200, 'SLKM8', 900), total=901)
        errs = bids.check(d)['errors']
        self.assertTrue(any('TOTAL' in e for e in errs))
        self.assertTrue(any('Only 700 in stock' in e for e in errs))

    def test_only_msft_orders_are_stock(self):
        other = SO.objects.create(so_number='VP-1', vendor=Vendor.objects.create(name='Vantage Point'),
                                  inbound_date=date(2026, 8, 1))
        self._line(self._pallet(other, 1, self.slkm8.mpn), 1, self.slkm8, 999)
        self.assertEqual({r['part']: r['harvested'] for r in bids.summary()}['SLKM8'], 700)

    def test_check_badges_explain_the_difference(self):
        d = self.draft((1, 'NT5CB64M16FP-DH', 5), (2, 'EP4CE15F23C9LN', 5), (3, 'SLKM8', 5))
        notes = [l['match_note'] for l in d['lines']]
        self.assertIn('后缀 “-DH”', notes[0])
        self.assertIn('S/5', notes[1])
        self.assertEqual(notes[2], '')
        self.assertIn('“G”', bids.explain('THGBMF6C1LBAIL', 'THGBMFG6C1LBAIL', 'near'))

    def test_conflicting_reading_prefers_the_one_that_matches(self):
        d = bids.normalize(bids.from_transcription({'total': None, 'lines': [
            {'line_number': 1, 'mpn': 'SLKM9', 'qty': 5}],
            'conflicts': [{'line_number': 1, 'field': 'mpn', 'values': ['SLKM9', 'SLKM8']}]}))
        self.assertEqual(d['lines'][0]['part'], 'SLKM8')
        self.assertIn('read as', d['lines'][0]['conflict'])


class ConfirmTests(StockFixture):
    def test_confirm_takes_stock_and_unreserve_gives_it_back(self):
        b = self.make_bid(self.draft((200, 'SLKM8', 350), (203, 'EP4CE15F23C9LN', 60), total=410))
        res = bids.confirm(b, b.draft)
        self.assertEqual(res, {'lines': 2, 'containers': 3, 'qty': 410})
        b.refresh_from_db()
        self.assertEqual(b.status, 'reserved')
        rows = {r['part']: r for r in bids.summary()}
        self.assertEqual((rows['SLKM8']['available'], rows['SLKM8']['reserved']), (350, 350))
        self.assertEqual(rows['EP4CE1SF23C9LN']['available'], 40)
        # The next bid starts where this one stopped.
        nxt = self.draft((1, 'SLKM8', 10))
        self.assertEqual(nxt['lines'][0]['allocations'], [{'checklist_id': self.c['new_slkm8'].id, 'qty': 10}])

        bids.ship(b, date(2026, 12, 5), 'Buyer Co', 'PO-1')
        rows = {r['part']: r for r in bids.summary()}
        self.assertEqual((rows['EP4CE1SF23C9LN']['shipped'], rows['EP4CE1SF23C9LN']['reserved']), (60, 0))
        with self.assertRaises(bids.BidError):
            bids.unreserve(b)                                       # shipped is final

    def test_snapshot_lists_every_part_and_is_frozen(self):
        b = self.make_bid(self.draft((1, 'SLKM8', 350)))
        bids.confirm(b, b.draft)
        snap = b.snapshot
        rows = {r['part']: r for r in snap['parts']}
        self.assertEqual(set(rows), {'SLKM8', 'EP4CE1SF23C9LN', 'NT5CB64M16FP'})     # untouched parts too
        self.assertEqual((rows['SLKM8']['before'], rows['SLKM8']['removed'], rows['SLKM8']['after']), (700, 350, 350))
        self.assertEqual((rows['NT5CB64M16FP']['removed'], rows['NT5CB64M16FP']['after']), (0, 40))
        self.assertEqual([(s['so_number'], s['before'], s['removed'], s['after']) for s in rows['SLKM8']['sos']],
                         [('S05-000617', 300, 300, 0), ('S06-000954', 400, 50, 350)])
        self.assertEqual((snap['before'], snap['removed'], snap['after']), (840, 350, 490))
        # A later bid starts from the first one's "after" and leaves its snapshot alone.
        b2 = self.make_bid(self.draft((1, 'SLKM8', 10)))
        bids.confirm(b2, b2.draft)
        self.assertEqual({r['part']: r['before'] for r in b2.snapshot['parts']}['SLKM8'], 350)
        b.refresh_from_db()
        self.assertEqual(b.snapshot, snap)
        bids.unreserve(b2)
        self.assertIsNone(b2.snapshot)

    def test_snapshot_freezes_earlier_bids_and_ledger_lists_all(self):
        first = self.make_bid(self.draft((1, 'SLKM8', 350)))
        bids.confirm(first, first.draft)
        second = self.make_bid(self.draft((1, 'SLKM8', 100), (2, 'EP4CE15F23C9LN', 10)))
        bids.confirm(second, second.draft)
        snap = second.snapshot
        self.assertEqual([h['id'] for h in snap['history']], [first.id])
        self.assertEqual(snap['history'][0]['parts'], [bids.fuzzy_key('SLKM8')])     # that bid's line order
        slk = {r['part']: r for r in snap['parts']}['SLKM8']
        # harvested = before this bid + what earlier bids took; − all bids = after.
        self.assertEqual((slk['harvested'], slk['earlier'], slk['before'], slk['removed'], slk['after']),
                         (700, {str(first.id): 350}, 350, 100, 250))
        self.assertEqual({s['so_number']: (s['harvested'], s['earlier']) for s in slk['sos']},
                         {'S05-000617': (300, {str(first.id): 300}), 'S06-000954': (400, {str(first.id): 50})})
        self.assertEqual(first.snapshot['history'], [])                     # nothing before the first
        led = bids.ledger()
        self.assertEqual([b['id'] for b in led['bids']], [first.id, second.id])
        row = {r['part']: r for r in led['parts']}['SLKM8']
        self.assertEqual((row['harvested'], row['removed'], row['available']),
                         (700, {str(first.id): 350, str(second.id): 100}, 250))
        # A released bid drops out of the live ledger.
        bids.unreserve(second)
        self.assertEqual([b['id'] for b in bids.ledger()['bids']], [first.id])

    def test_unreserve(self):
        b = self.make_bid(self.draft((200, 'SLKM8', 100)))
        bids.confirm(b, b.draft)
        bids.unreserve(b)
        self.assertEqual(BidAllocation.objects.count(), 0)
        self.assertEqual(b.status, 'ready')
        self.assertEqual({r['part']: r['available'] for r in bids.summary()}['SLKM8'], 700)

    def test_stale_draft_is_refused(self):
        first = self.make_bid(self.draft((1, 'SLKM8', 300)))
        second = self.make_bid(self.draft((1, 'SLKM8', 300)))      # same FIFO pick
        bids.confirm(first, first.draft)
        with self.assertRaises(bids.BidError) as cm:
            bids.confirm(second, second.draft)
        self.assertEqual(cm.exception.status, 409)

    def test_owner_pick_is_learned(self):
        d = self.draft((1, 'RAM-8G-PC3', 10))
        d['lines'][0].update(match='owner', part_key=bids.fuzzy_key('SLKM8'))
        b = self.make_bid(bids.normalize(d))
        bids.confirm(b, b.draft)
        self.assertEqual(BidPartAlias.objects.get().part, 'SLKM8')
        self.assertEqual(bids.resolve('RAM-8G-PC3', bids.stock())[1], 'alias')


class GuardTests(StockFixture):
    def setUp(self):
        super().setUp()
        b = self.make_bid(self.draft((1, 'SLKM8', 200)))
        bids.confirm(b, b.draft)
        self.row = self.c['old_slkm8']
        self.client = api_client()

    def url(self, row):
        return f'/product/pallets/{row.pallet_id}/checklists/{row.id}/'

    def test_sold_line_cannot_drop_below_sold_or_go_ng_or_be_deleted(self):
        self.assertEqual(self.client.put(self.url(self.row), {'qty': 150}, format='json').status_code, 400)
        self.assertEqual(self.client.put(self.url(self.row), {'is_ng': True}, format='json').status_code, 400)
        self.assertEqual(self.client.put(self.url(self.row), {'qty': 250}, format='json').status_code, 200)
        self.assertEqual(self.client.delete(self.url(self.row)).status_code, 400)
        self.assertEqual(self.client.delete(f'/product/sos/{self.old.id}/pallets/{self.p_old.id}/').status_code, 400)
        self.assertEqual(self.client.delete(f'/product/sos/{self.old.id}/').status_code, 400)
        self.assertTrue(Checklist.objects.filter(pk=self.row.pk).exists())
        # An unsold line is unaffected.
        self.assertEqual(self.client.put(self.url(self.c['new_nanya']), {'qty': 1}, format='json').status_code, 200)


@override_settings(MEDIA_ROOT=MEDIA, CHECKLIST_SCAN_INLINE=True, CHECKLIST_SCAN_BACKEND='analyzer',
                   IMAGE_ANALYZER_URL='http://analyzer.test:8101', IMAGE_ANALYZER_API_KEY='k',
                   IMAGE_ANALYZER_HMAC_SECRET=SECRET,
                   IMAGE_ANALYZER_CALLBACK_URL='http://dell.test/product/checklist-scans/analyzer-callback/')
class ApiTests(StockFixture):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.client = api_client()

    def _callback(self, payload):
        body = json.dumps(payload).encode()
        ts = str(int(time.time()))
        sig = 'sha256=' + hmac.new(SECRET.encode(), ts.encode() + b'.' + body, hashlib.sha256).hexdigest()
        return self.client.generic('POST', CALLBACK, body, content_type='application/json',
                                   HTTP_X_IA_TIMESTAMP=ts, HTTP_X_IA_SIGNATURE=sig)

    def test_screenshot_flow_end_to_end(self):
        with mock.patch('product.bid_scan.requests.post') as post:
            post.return_value = mock.Mock(status_code=202, json=lambda: {'status': 'queued'})
            r = self.client.post('/product/bids/', {'image': jpeg('paul.jpg')}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        bid = r.json()
        self.assertEqual(bid['status'], 'processing')
        self.assertEqual(post.call_args.kwargs['data']['profile'], 'bid-table')
        self.assertEqual(post.call_args.kwargs['data']['task_id'], f'bid-scan-{bid["id"]}-a1')

        texts = {'strip1': '200 | SLKM8 | 350 | Intel | Chipset | PCH\n210 | NT5CB64M16FP-DH | 40 | Nanya | DRAM | x',
                 'strip2': 'TOTAL | 390'}
        r = self._callback({'task_id': f'bid-scan-{bid["id"]}-a1', 'status': 'done', 'model': 'qwen',
                            'results': [{'status': 'ok', 'texts': texts}]})
        self.assertEqual(r.json(), {'ok': True, 'applied': True})

        d = self.client.get(f'/product/bids/{bid["id"]}/').json()
        self.assertEqual(d['status'], 'ready')
        self.assertEqual(d['check']['errors'], [])
        self.assertEqual(d['check']['sum'], 390)
        self.assertIn(bids.fuzzy_key('SLKM8'), d['containers'])

        r = self.client.post(f'/product/bids/{bid["id"]}/confirm/', {'draft': d['draft']}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['status'], 'reserved')
        self.assertEqual(len(r.json()['pick_list']), 3)
        inv = {p['part']: p for p in self.client.get('/product/bids/inventory/').json()}
        self.assertEqual(inv['SLKM8']['available'], 350)
        self.assertEqual(inv['NT5CB64M16FP']['available'], 0)

        r = self.client.post(f'/product/bids/{bid["id"]}/ship/', {'shipped_date': '2026-12-05', 'po_number': 'PO9'},
                             format='json')
        self.assertEqual((r.json()['status'], r.json()['po_number']), ('shipped', 'PO9'))
        log = [e['msg'] for e in r.json()['log']]
        for expected in ('截图已上传', '发送截图', '已接收', '收到 office', '识别完成', '已对到库存料号 2 / 2',
                         '确认扣库存', '标记出货'):
            self.assertTrue(any(expected in m for m in log), (expected, log))

    def test_unreachable_analyzer_is_logged_as_error(self):
        import requests as rq
        with mock.patch('product.bid_scan.requests.post', side_effect=rq.ConnectionError('down')):
            r = self.client.post('/product/bids/', {'image': jpeg('paul.jpg')}, format='multipart')
        b = r.json()
        self.assertEqual(b['status'], 'failed')
        self.assertEqual(b['log'][-1]['level'], 'error')
        self.assertIn('网络或 office 服务器问题', b['log'][-1]['msg'])

    def test_ship_needs_only_the_pickup_date(self):
        r = self.client.post('/product/bids/', {'name': 'X'}, format='json')
        bid_id = r.json()['id']
        d = self.client.post(f'/product/bids/{bid_id}/draft/', {'draft': {'lines': [
            {'mpn_text': 'SLKM8', 'qty': 5}]}}, format='json').json()['draft']
        self.client.post(f'/product/bids/{bid_id}/confirm/', {'draft': d}, format='json')
        r = self.client.post(f'/product/bids/{bid_id}/ship/', {'shipped_date': '', 'buyer': '', 'po_number': ''},
                             format='json')
        self.assertEqual(r.status_code, 400)                       # no pick-up date
        r = self.client.post(f'/product/bids/{bid_id}/ship/', {'shipped_date': '2026-12-05', 'buyer': '', 'po_number': ''},
                             format='json')
        self.assertEqual((r.status_code, r.json()['status'], r.json()['buyer'], r.json()['po_number']),
                         (200, 'shipped', '', ''))

    def test_manual_bid_and_permissions(self):
        r = self.client.post('/product/bids/', {'name': 'By hand'}, format='json')
        self.assertEqual((r.status_code, r.json()['status']), (201, 'ready'))
        r = self.client.post(f'/product/bids/{r.json()["id"]}/draft/', {'draft': {'lines': [
            {'mpn_text': 'SLKM8', 'qty': 5}]}}, format='json')
        self.assertEqual(r.json()['check']['errors'], [])
        self.assertEqual(api_client('n_user').get('/product/bids/').status_code, 403)

    def test_checklist_callbacks_still_reach_checklist_scans(self):
        r = self._callback({'task_id': 'checklist-scan-999-a1', 'status': 'done', 'results': []})
        self.assertEqual(r.json(), {'ok': True, 'applied': False})
