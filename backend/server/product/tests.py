from datetime import date, datetime
import json

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from product.models import Vendor, SO, Pallet, Box, Checklist, MPN, Chip, ChipBrand, PalletMPN, PalletChipNG


def make_pallet(so_number='SO112750', licence='hdh77', gateload='1'):
    vendor, _ = Vendor.objects.get_or_create(name='TestVendor')
    so = SO.objects.create(
        so_number=so_number, vendor=vendor, inbound_date=date(2026, 8, 10)
    )
    return Pallet.objects.create(
        so=so, pallet_seq=1, licence_number=licence,
        gateload_number=gateload, qty=1,
    )


class PalletBarcodeTests(TestCase):
    def test_all_three_segments(self):
        self.assertEqual(make_pallet().compose_barcode(), 'SO112750-hdh77-1')

    def test_blank_gateload_is_skipped(self):
        self.assertEqual(make_pallet(gateload='').compose_barcode(), 'SO112750-hdh77')

    def test_so_only(self):
        """流程②：客户只给 SO，licence/gateload 为空时不留下悬空的连字符。"""
        self.assertEqual(
            make_pallet(licence='', gateload='').compose_barcode(), 'SO112750'
        )

    def test_box_label_is_the_pallet_label(self):
        pallet = make_pallet()
        self.assertEqual(Box.compose_barcode(pallet), 'SO112750-hdh77-1')


class ChecklistNextIndexTests(TestCase):
    def test_empty_pallet_starts_at_one(self):
        self.assertEqual(Checklist.next_index(make_pallet()), 1)

    def test_continues_from_the_highest_used(self):
        pallet = make_pallet()
        Checklist.objects.create(pallet=pallet, barcode='SO112750-hdh77-1-1')
        Checklist.objects.create(pallet=pallet, barcode='SO112750-hdh77-1-2')
        self.assertEqual(Checklist.next_index(pallet), 3)

    def test_survives_a_pallet_relabel(self):
        """序号从条码末尾读，托盘的 licence 后来被改也不会重号。"""
        pallet = make_pallet()
        Checklist.objects.create(pallet=pallet, barcode='SO112750-hdh77-1-1')
        pallet.licence_number = 'newlic'
        pallet.save()
        self.assertEqual(Checklist.next_index(pallet), 2)
        self.assertEqual(
            Checklist.compose_barcode(pallet, 2), 'SO112750-newlic-1-2'
        )

    def test_non_numeric_tail_ignored(self):
        pallet = make_pallet()
        Checklist.objects.create(pallet=pallet, barcode='SO112750-hdh77-1-X')
        self.assertEqual(Checklist.next_index(pallet), 1)

    def test_numbering_is_per_pallet(self):
        a = make_pallet(so_number='SO-A')
        b = make_pallet(so_number='SO-B')
        Checklist.objects.create(pallet=a, barcode='SO-A-hdh77-1-7')
        self.assertEqual(Checklist.next_index(b), 1)


@override_settings(SCANNER_API_KEY='test-key')
class PalletLookupTests(TestCase):
    URL = '/product/scanner/pallets/lookup/'

    def test_requires_api_key(self):
        make_pallet()
        resp = self.client.get(self.URL, {'barcode': 'hdh77'})
        self.assertEqual(resp.status_code, 401)
        self.assertFalse(resp.json()['success'])

    def test_returns_pallet_fields(self):
        pallet = make_pallet()
        Box.objects.create(pallet=pallet, barcode='SO112750-hdh77-1')
        Checklist.objects.create(pallet=pallet, barcode='SO112750-hdh77-1-1')
        resp = self.client.get(
            self.URL, {'barcode': 'hdh77'}, HTTP_X_API_KEY='test-key'
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()['data']
        self.assertEqual(data['pallet_id'], pallet.id)
        self.assertEqual(data['so_number'], 'SO112750')
        self.assertEqual(data['vendor_name'], 'TestVendor')
        self.assertEqual(data['licence_number'], 'hdh77')
        self.assertEqual(data['gateload_number'], '1')
        self.assertEqual(data['pallet_barcode'], 'SO112750-hdh77-1')
        self.assertEqual(data['existing_box_count'], 1)
        self.assertEqual(data['existing_checklist_count'], 1)
        self.assertFalse(data['multiple_matches'])

    def test_missing_pallet_returns_404(self):
        resp = self.client.get(
            self.URL, {'barcode': 'nope'}, HTTP_X_API_KEY='test-key'
        )
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.json()['success'])

    def test_blank_barcode_returns_404(self):
        resp = self.client.get(self.URL, HTTP_X_API_KEY='test-key')
        self.assertEqual(resp.status_code, 404)

    def test_duplicate_licence_takes_newest_and_flags(self):
        make_pallet(so_number='SO-OLD')
        newer = make_pallet(so_number='SO-NEW')
        resp = self.client.get(
            self.URL, {'barcode': 'hdh77'}, HTTP_X_API_KEY='test-key'
        )
        data = resp.json()['data']
        self.assertEqual(data['pallet_id'], newer.id)
        self.assertTrue(data['multiple_matches'])


@override_settings(SCANNER_API_KEY='test-key')
class BulkBoxCreateTests(TestCase):
    """数量补齐语义：len(boxes) 是设备认为的总箱数，服务器只增不减。"""

    def url(self, pallet):
        return f'/product/scanner/pallets/{pallet.id}/boxes/bulk/'

    def post(self, pallet, boxes, key='test-key'):
        return self.client.post(
            self.url(pallet), data=json.dumps({'boxes': boxes}),
            content_type='application/json', HTTP_X_API_KEY=key,
        )

    def test_requires_api_key(self):
        pallet = make_pallet()
        resp = self.client.post(
            self.url(pallet), data=json.dumps({'boxes': []}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 401)

    def test_creates_up_to_the_reported_count(self):
        pallet = make_pallet()
        resp = self.post(pallet, [{'note': 'a'}, {'note': 'b'}, {'note': 'c'}])
        self.assertEqual(resp.status_code, 200)
        data = resp.json()['data']
        self.assertEqual(len(data['created']), 3)
        self.assertEqual(data['total'], 3)
        self.assertEqual(Box.objects.filter(pallet=pallet).count(), 3)
        self.assertEqual(
            list(Box.objects.filter(pallet=pallet).values_list('note', flat=True)),
            ['a', 'b', 'c'],
        )

    def test_every_box_carries_the_pallet_barcode(self):
        pallet = make_pallet()
        self.post(pallet, [{}, {}])
        self.assertEqual(
            list(Box.objects.filter(pallet=pallet).values_list('barcode', flat=True)),
            ['SO112750-hdh77-1', 'SO112750-hdh77-1'],
        )

    def test_client_supplied_barcode_is_ignored(self):
        """条码由服务器统一组装，设备传什么都不算数——否则两边各拼一次迟早拼不一样。"""
        pallet = make_pallet()
        self.post(pallet, [{'barcode': 'device-made-this-up'}])
        self.assertEqual(
            Box.objects.get(pallet=pallet).barcode, 'SO112750-hdh77-1'
        )

    def test_repeat_upload_is_a_noop(self):
        pallet = make_pallet()
        self.post(pallet, [{}, {}])
        resp = self.post(pallet, [{}, {}])
        data = resp.json()['data']
        self.assertEqual(data['created'], [])
        self.assertEqual(data['total'], 2)
        self.assertEqual(Box.objects.filter(pallet=pallet).count(), 2)

    def test_tops_up_the_difference_only(self):
        pallet = make_pallet()
        self.post(pallet, [{}, {}])
        resp = self.post(pallet, [{}, {}, {'note': 'third'}])
        data = resp.json()['data']
        self.assertEqual(len(data['created']), 1)
        self.assertEqual(len(data['skipped']), 2)
        self.assertEqual(data['total'], 3)
        newest = Box.objects.filter(pallet=pallet).order_by('id').last()
        self.assertEqual(newest.note, 'third')

    def test_smaller_upload_never_deletes(self):
        pallet = make_pallet()
        self.post(pallet, [{}, {}, {}])
        resp = self.post(pallet, [{}])
        self.assertEqual(resp.json()['data']['total'], 3)
        self.assertEqual(Box.objects.filter(pallet=pallet).count(), 3)

    def test_legacy_suffixed_rows_count_toward_the_total(self):
        """旧的 -C{n} 行仍然算箱数，不会被再补一遍。"""
        pallet = make_pallet()
        Box.objects.create(pallet=pallet, barcode='SO112750-hdh77-1-C1')
        Box.objects.create(pallet=pallet, barcode='SO112750-hdh77-1-C2')
        resp = self.post(pallet, [{}, {}, {}])
        self.assertEqual(len(resp.json()['data']['created']), 1)
        self.assertEqual(Box.objects.filter(pallet=pallet).count(), 3)

    def test_empty_list_is_success(self):
        pallet = make_pallet()
        resp = self.post(pallet, [])
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json()['data'], {'created': [], 'skipped': [], 'total': 0}
        )

    def test_unknown_pallet_returns_404(self):
        resp = self.client.post(
            '/product/scanner/pallets/999999/boxes/bulk/',
            data=json.dumps({'boxes': []}),
            content_type='application/json', HTTP_X_API_KEY='test-key',
        )
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.json()['success'])

    def test_bare_string_element_rejected(self):
        pallet = make_pallet()
        resp = self.client.post(
            self.url(pallet), data=json.dumps({'boxes': ['bare-string']}),
            content_type='application/json', HTTP_X_API_KEY='test-key',
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('object', resp.json()['error'].lower())

    def test_list_element_rejected(self):
        pallet = make_pallet()
        resp = self.client.post(
            self.url(pallet), data=json.dumps({'boxes': [['list', 'item']]}),
            content_type='application/json', HTTP_X_API_KEY='test-key',
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('object', resp.json()['error'].lower())

    def test_non_string_note_rejected(self):
        pallet = make_pallet()
        resp = self.client.post(
            self.url(pallet), data=json.dumps({'boxes': [{'note': 123}]}),
            content_type='application/json', HTTP_X_API_KEY='test-key',
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('string', resp.json()['error'].lower())

    def test_top_level_array_body_rejected_not_500(self):
        """A top-level JSON array makes request.data a list, which has no
        .get(). Must be caught and answered with the {"success": ...}
        envelope, not surfaced as an unhandled 500."""
        pallet = make_pallet()
        resp = self.client.post(
            self.url(pallet), data=json.dumps([{'note': 'x'}]),
            content_type='application/json', HTTP_X_API_KEY='test-key',
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()['success'])


@override_settings(SCANNER_API_KEY='test-key')
class ScannerBoxListTests(TestCase):
    def url(self, pallet):
        return f'/product/scanner/pallets/{pallet.id}/boxes/'

    def test_requires_api_key(self):
        pallet = make_pallet()
        self.assertEqual(self.client.get(self.url(pallet)).status_code, 401)

    def test_lists_boxes(self):
        pallet = make_pallet()
        Box.objects.create(pallet=pallet, barcode='SO112750-hdh77-1', note='n')
        Box.objects.create(pallet=pallet, barcode='SO112750-hdh77-1')
        resp = self.client.get(self.url(pallet), HTTP_X_API_KEY='test-key')
        self.assertEqual(resp.status_code, 200)
        boxes = resp.json()['data']['boxes']
        self.assertEqual(len(boxes), 2)
        self.assertEqual(boxes[0]['barcode'], 'SO112750-hdh77-1')
        self.assertEqual(boxes[0]['note'], 'n')
        # Pin the wire format: it must be a timezone-aware ISO-8601 string
        # (USE_TZ=True / TIME_ZONE='UTC' means this is really UTC, not
        # local time) so the Dart client's DateTime.parse(...).toLocal()
        # contract has something real to parse.
        parsed = datetime.fromisoformat(boxes[0]['created_at'])
        self.assertIsNotNone(parsed.tzinfo)
        self.assertIsNotNone(parsed.tzinfo.utcoffset(parsed))

    def test_empty_pallet(self):
        pallet = make_pallet()
        resp = self.client.get(self.url(pallet), HTTP_X_API_KEY='test-key')
        self.assertEqual(resp.json()['data']['boxes'], [])

    def test_unknown_pallet_returns_404(self):
        resp = self.client.get(
            '/product/scanner/pallets/999999/boxes/', HTTP_X_API_KEY='test-key'
        )
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.json()['success'])


@override_settings(SCANNER_API_KEY='test-key')
class ScannerChecklistCreateTests(TestCase):
    def url(self, pallet):
        return f'/product/scanner/pallets/{pallet.id}/checklists/bulk/'

    def post(self, pallet, body, key='test-key'):
        return self.client.post(
            self.url(pallet), data=json.dumps(body),
            content_type='application/json', HTTP_X_API_KEY=key,
        )

    def test_requires_api_key(self):
        pallet = make_pallet()
        resp = self.client.post(
            self.url(pallet), data=json.dumps({'count': 1}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 401)

    def test_server_composes_sequential_barcodes(self):
        pallet = make_pallet()
        resp = self.post(pallet, {'items': [{}, {}, {}]})
        self.assertEqual(resp.status_code, 200)
        rows = resp.json()['data']['checklists']
        self.assertEqual(
            [r['barcode'] for r in rows],
            ['SO112750-hdh77-1-1', 'SO112750-hdh77-1-2', 'SO112750-hdh77-1-3'],
        )

    def test_second_call_continues_the_sequence(self):
        pallet = make_pallet()
        self.post(pallet, {'items': [{}, {}]})
        resp = self.post(pallet, {'items': [{}]})
        self.assertEqual(
            [r['barcode'] for r in resp.json()['data']['checklists']],
            ['SO112750-hdh77-1-3'],
        )

    def test_stores_brand_model_qty(self):
        pallet = make_pallet()
        resp = self.post(pallet, {'items': [
            {'brand': 'Dell', 'model': 'OptiPlex 7010', 'qty': 12},
        ]})
        row = resp.json()['data']['checklists'][0]
        self.assertEqual(row['brand'], 'Dell')
        self.assertEqual(row['model'], 'OptiPlex 7010')
        self.assertEqual(row['qty'], 12)

    def test_all_three_fields_are_optional(self):
        pallet = make_pallet()
        row = self.post(pallet, {'items': [{}]}).json()['data']['checklists'][0]
        self.assertEqual(row['brand'], '')
        self.assertEqual(row['model'], '')
        self.assertIsNone(row['qty'])

    def test_count_shorthand_creates_blank_rows(self):
        pallet = make_pallet()
        resp = self.post(pallet, {'count': 2})
        self.assertEqual(len(resp.json()['data']['checklists']), 2)

    def test_neither_items_nor_count_rejected(self):
        pallet = make_pallet()
        resp = self.post(pallet, {})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()['success'])

    def test_empty_items_rejected(self):
        pallet = make_pallet()
        resp = self.post(pallet, {'items': []})
        self.assertEqual(resp.status_code, 400)

    def test_bare_string_item_rejected(self):
        pallet = make_pallet()
        resp = self.post(pallet, {'items': ['bare-string']})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('object', resp.json()['error'].lower())

    def test_non_string_brand_rejected(self):
        pallet = make_pallet()
        resp = self.post(pallet, {'items': [{'brand': 123}]})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('string', resp.json()['error'].lower())

    def test_unparseable_qty_stored_as_null(self):
        pallet = make_pallet()
        row = self.post(
            pallet, {'items': [{'qty': 'abc'}]}
        ).json()['data']['checklists'][0]
        self.assertIsNone(row['qty'])

    def test_top_level_array_body_rejected_not_500(self):
        pallet = make_pallet()
        resp = self.client.post(
            self.url(pallet), data=json.dumps([{'brand': 'Dell'}]),
            content_type='application/json', HTTP_X_API_KEY='test-key',
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()['success'])

    def test_unknown_pallet_returns_404(self):
        resp = self.client.post(
            '/product/scanner/pallets/999999/checklists/bulk/',
            data=json.dumps({'count': 1}),
            content_type='application/json', HTTP_X_API_KEY='test-key',
        )
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.json()['success'])


@override_settings(SCANNER_API_KEY='test-key')
class ScannerChecklistListTests(TestCase):
    def url(self, pallet):
        return f'/product/scanner/pallets/{pallet.id}/checklists/'

    def test_requires_api_key(self):
        pallet = make_pallet()
        self.assertEqual(self.client.get(self.url(pallet)).status_code, 401)

    def test_lists_checklists(self):
        pallet = make_pallet()
        Checklist.objects.create(
            pallet=pallet, barcode='SO112750-hdh77-1-1', brand='Dell', qty=4
        )
        resp = self.client.get(self.url(pallet), HTTP_X_API_KEY='test-key')
        self.assertEqual(resp.status_code, 200)
        rows = resp.json()['data']['checklists']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['barcode'], 'SO112750-hdh77-1-1')
        self.assertEqual(rows[0]['brand'], 'Dell')
        self.assertEqual(rows[0]['qty'], 4)
        parsed = datetime.fromisoformat(rows[0]['created_at'])
        self.assertIsNotNone(parsed.tzinfo)

    def test_empty_pallet(self):
        pallet = make_pallet()
        resp = self.client.get(self.url(pallet), HTTP_X_API_KEY='test-key')
        self.assertEqual(resp.json()['data']['checklists'], [])

    def test_unknown_pallet_returns_404(self):
        resp = self.client.get(
            '/product/scanner/pallets/999999/checklists/',
            HTTP_X_API_KEY='test-key',
        )
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.json()['success'])


class DeletionSemanticsTests(TestCase):
    """Pins what deleting rows does across the Pallet -> Box / Checklist edges.

    These are deliberate product decisions, not accidents of the schema — if one of
    these tests starts failing, the behaviour was changed, not fixed.
    """

    def _stock(self, pallet, boxes=3, labels=5):
        for _ in range(boxes):
            Box.objects.create(pallet=pallet, barcode=Box.compose_barcode(pallet))
        for n in range(1, labels + 1):
            Checklist.objects.create(pallet=pallet, barcode=Checklist.compose_barcode(pallet, n))

    def test_deleting_every_box_leaves_the_checklist_intact(self):
        """清單 挂在 Pallet 而不是 Box：切完之后箱子已经拆开了,
        贴在切出来的料上的标签不是箱子的子记录。"""
        pallet = make_pallet()
        self._stock(pallet)
        pallet.boxes.all().delete()
        self.assertEqual(pallet.boxes.count(), 0)
        self.assertEqual(pallet.checklists.count(), 5)

    def test_deleting_boxes_does_not_disturb_checklist_numbering(self):
        pallet = make_pallet()
        self._stock(pallet)
        pallet.boxes.all().delete()
        self.assertEqual(Checklist.next_index(pallet), 6)

    def test_checklist_numbers_are_reused_after_deletion(self):
        """Deliberate: 删除一行 = 这张标签作废(打错了、没发出去),
        号码收回重用。前提是工人只在标签贴出去之前删。"""
        pallet = make_pallet()
        self._stock(pallet)
        pallet.checklists.filter(barcode__endswith='-5').delete()
        pallet.checklists.filter(barcode__endswith='-4').delete()
        self.assertEqual(Checklist.next_index(pallet), 4)

        pallet.checklists.all().delete()
        self.assertEqual(Checklist.next_index(pallet), 1)

    def test_deleting_the_pallet_cascades_to_both(self):
        pallet = make_pallet()
        self._stock(pallet)
        pallet.delete()
        self.assertEqual(Box.objects.count(), 0)
        self.assertEqual(Checklist.objects.count(), 0)


class MpnStatusTests(TestCase):
    """Current / Finished lifecycle on MPN: the ?status= filter and the bulk move."""

    def setUp(self):
        from rest_framework.test import APIClient
        User = get_user_model()
        self.user = User.objects.create_user(username='u', password='p')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_list_filters_by_status(self):
        MPN.objects.filter(name='NETWORK-SWITCH-MIXED').delete()   # seeded by migration 0061
        MPN.objects.create(name='CUR')
        MPN.objects.create(name='FIN', is_finished=True)
        # No param → everything (unchanged, backward compatible)
        resp = self.client.get('/product/mpns/')
        self.assertEqual({m['name'] for m in resp.json()}, {'CUR', 'FIN'})
        # Current only
        resp = self.client.get('/product/mpns/', {'status': 'current'})
        self.assertEqual({m['name'] for m in resp.json()}, {'CUR'})
        # Finished only
        resp = self.client.get('/product/mpns/', {'status': 'finished'})
        self.assertEqual({m['name'] for m in resp.json()}, {'FIN'})

    def test_serializer_exposes_is_finished(self):
        MPN.objects.create(name='X', is_finished=True)
        row = self.client.get('/product/mpns/', {'status': 'finished'}).json()[0]
        self.assertTrue(row['is_finished'])

    def test_bulk_status_moves_only_the_named_ids(self):
        a = MPN.objects.create(name='A')
        b = MPN.objects.create(name='B')
        c = MPN.objects.create(name='C')
        resp = self.client.post(
            '/product/mpns/bulk-status/',
            {'ids': [a.id, b.id], 'is_finished': True}, format='json',
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['updated'], 2)
        a.refresh_from_db(); b.refresh_from_db(); c.refresh_from_db()
        self.assertTrue(a.is_finished)
        self.assertTrue(b.is_finished)
        self.assertFalse(c.is_finished)

    def test_bulk_status_moves_back_to_current(self):
        a = MPN.objects.create(name='A', is_finished=True)
        self.client.post(
            '/product/mpns/bulk-status/',
            {'ids': [a.id], 'is_finished': False}, format='json',
        )
        a.refresh_from_db()
        self.assertFalse(a.is_finished)

    def test_bulk_status_requires_auth(self):
        a = MPN.objects.create(name='A')
        self.client.force_authenticate(user=None)
        resp = self.client.post(
            '/product/mpns/bulk-status/',
            {'ids': [a.id], 'is_finished': True}, format='json',
        )
        self.assertIn(resp.status_code, (401, 403))

    def test_bulk_status_rejects_empty_ids(self):
        resp = self.client.post(
            '/product/mpns/bulk-status/',
            {'ids': [], 'is_finished': True}, format='json',
        )
        self.assertEqual(resp.status_code, 400)

    def test_bulk_status_rejects_non_boolean_flag(self):
        a = MPN.objects.create(name='A')
        resp = self.client.post(
            '/product/mpns/bulk-status/',
            {'ids': [a.id], 'is_finished': 'yes'}, format='json',
        )
        self.assertEqual(resp.status_code, 400)


def make_so_with_pallets(n=2, so_number='S05-000617'):
    vendor, _ = Vendor.objects.get_or_create(name='MSFT')
    so = SO.objects.create(so_number=so_number, vendor=vendor, inbound_date=date(2026, 9, 28))
    pallets = [
        Pallet.objects.create(so=so, pallet_seq=i + 1, licence_number=f'LP{i + 1}', qty=1)
        for i in range(n)
    ]
    return so, pallets


class EffectiveBoardQtyTests(TestCase):
    def test_sum_of_mpn_rows(self):
        _, (p, _) = make_so_with_pallets()
        PalletMPN.objects.create(pallet=p, mpn=MPN.objects.create(name='A'), board_qty=20)
        PalletMPN.objects.create(pallet=p, mpn=MPN.objects.create(name='B'), board_qty=15)
        self.assertEqual(p.effective_board_qty, 35)
        self.assertFalse(p.board_qty_is_legacy)

    def test_mpn_rows_override_legacy_value(self):
        _, (p, _) = make_so_with_pallets()
        p.board_qty = 40
        p.save()
        PalletMPN.objects.create(pallet=p, mpn=MPN.objects.create(name='A'), board_qty=35)
        self.assertEqual(p.effective_board_qty, 35)
        self.assertFalse(p.board_qty_is_legacy)

    def test_blank_qty_rows_count_as_zero(self):
        _, (p, _) = make_so_with_pallets()
        p.board_qty = 40
        p.save()
        PalletMPN.objects.create(pallet=p, mpn=MPN.objects.create(name='A'), board_qty=None)
        self.assertEqual(p.effective_board_qty, 0)

    def test_no_rows_falls_back_to_legacy(self):
        _, (p, _) = make_so_with_pallets()
        p.board_qty = 40
        p.save()
        self.assertEqual(p.effective_board_qty, 40)
        self.assertTrue(p.board_qty_is_legacy)

    def test_no_rows_no_legacy_is_none_and_not_flagged(self):
        _, (p, _) = make_so_with_pallets()
        self.assertIsNone(p.effective_board_qty)
        self.assertFalse(p.board_qty_is_legacy)

    def test_same_mpn_on_two_pallets_kept_separate(self):
        _, (p1, p2) = make_so_with_pallets()
        m = MPN.objects.create(name='DCS-7060CX-32S')
        PalletMPN.objects.create(pallet=p1, mpn=m, board_qty=20)
        PalletMPN.objects.create(pallet=p2, mpn=m, board_qty=18)
        self.assertEqual(p1.effective_board_qty, 20)
        self.assertEqual(p2.effective_board_qty, 18)

    def test_pallet_mpn_unique(self):
        from django.db import IntegrityError
        _, (p, _) = make_so_with_pallets()
        m = MPN.objects.create(name='A')
        PalletMPN.objects.create(pallet=p, mpn=m)
        with self.assertRaises(IntegrityError):
            PalletMPN.objects.create(pallet=p, mpn=m)


class ChecklistChipRuleTests(TestCase):
    def test_chip_allowed_only_when_its_mpn_is_on_the_pallet(self):
        _, (p1, p2) = make_so_with_pallets()
        m = MPN.objects.create(name='A')
        chip = Chip.objects.create(mpn=m, chip_mpn='BCM56960B1KFSBG')
        PalletMPN.objects.create(pallet=p1, mpn=m)
        self.assertTrue(Checklist.chip_allowed(p1, chip))
        self.assertFalse(Checklist.chip_allowed(p2, chip))

    def test_text_from_chip(self):
        brand = ChipBrand.objects.create(name='Broadcom')
        chip = Chip.objects.create(mpn=MPN.objects.create(name='A'), brand=brand, chip_mpn='BCM56960B1KFSBG')
        self.assertEqual(Checklist.text_from_chip(chip), ('Broadcom', 'BCM56960B1KFSBG'))

    def test_text_from_chip_without_brand(self):
        chip = Chip.objects.create(mpn=MPN.objects.create(name='A'), chip_mpn='X1')
        self.assertEqual(Checklist.text_from_chip(chip), ('', 'X1'))

    def test_checklist_use_count(self):
        _, (p, _) = make_so_with_pallets()
        m = MPN.objects.create(name='A')
        chip = Chip.objects.create(mpn=m, chip_mpn='X1')
        row = PalletMPN.objects.create(pallet=p, mpn=m)
        Checklist.objects.create(pallet=p, barcode='b-1', chip=chip)
        Checklist.objects.create(pallet=p, barcode='b-2', chip=chip)
        Checklist.objects.create(pallet=p, barcode='b-3')
        self.assertEqual(row.checklist_use_count(), 2)


class BoardCountApiTests(TestCase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.so, (self.p1, self.p2) = make_so_with_pallets()
        self.m = MPN.objects.create(name='DCS-7060CX-32S')
        PalletMPN.objects.create(pallet=self.p1, mpn=self.m, board_qty=20)
        PalletMPN.objects.create(pallet=self.p2, mpn=self.m, board_qty=18)

    def test_so_total_sums_every_pallet(self):
        self.assertEqual(self.so.total_board_count, 38)
        self.assertEqual(self.so.total_board_qty, 38)

    def test_so_total_includes_legacy_pallet(self):
        Pallet.objects.create(so=self.so, pallet_seq=3, qty=1, board_qty=7)
        self.assertEqual(self.so.total_board_count, 45)

    def test_so_detail_pallet_fields(self):
        data = self.client.get(f'/product/sos/{self.so.id}/').json()
        self.assertEqual(data['total_board_count'], 38)
        p = next(x for x in data['pallets'] if x['id'] == self.p1.id)
        self.assertEqual(p['board_qty'], 20)
        self.assertFalse(p['board_qty_is_legacy'])
        self.assertNotIn('board_count', p)

    def test_pallet_board_qty_is_read_only(self):
        self.client.put(f'/product/sos/{self.so.id}/pallets/{self.p1.id}/', {'board_qty': 99}, format='json')
        self.p1.refresh_from_db()
        self.assertIsNone(self.p1.board_qty)

    def test_mpn_board_count_across_pallets_and_sos(self):
        _, (other,) = make_so_with_pallets(1, so_number='S05-OTHER')
        PalletMPN.objects.create(pallet=other, mpn=self.m, board_qty=5)
        self.assertEqual(self.m.board_total(), 43)
        self.assertEqual(self.m.board_total(so_id=self.so.id), 38)
        row = self.client.get('/product/mpns/', {'so': self.so.id}).json()[0]
        self.assertEqual(row['board_count'], 43)
        self.assertEqual(row['so_board_count'], 38)
        self.assertIsNotNone(row['latest_board_date'])

    def test_mpn_delete_blocked_while_on_a_pallet(self):
        resp = self.client.delete(f'/product/mpns/{self.m.id}/')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('2 pallet', resp.json()['error'])


class PalletMpnApiTests(TestCase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.so, (self.p1, self.p2) = make_so_with_pallets()
        self.a = MPN.objects.create(name='DCS-7060CX-32S')
        self.b = MPN.objects.create(name='MPN2')
        self.url = f'/product/pallets/{self.p1.id}/mpns/'

    def test_add_several(self):
        resp = self.client.post(self.url, {'items': [{'mpn': self.a.id, 'board_qty': 20},
                                                     {'mpn': self.b.id, 'board_qty': None}]}, format='json')
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(len(resp.json()), 2)
        self.assertEqual(self.p1.effective_board_qty, 20)

    def test_list_fields(self):
        PalletMPN.objects.create(pallet=self.p1, mpn=self.a, board_qty=20)
        row = self.client.get(self.url).json()[0]
        for key in ('id', 'pallet', 'mpn', 'mpn_name', 'part_type', 'chips_per_board',
                    'board_qty', 'checklist_use_count', 'created_at'):
            self.assertIn(key, row)
        self.assertEqual(row['mpn_name'], 'DCS-7060CX-32S')

    def test_already_on_pallet_rejected(self):
        PalletMPN.objects.create(pallet=self.p1, mpn=self.a)
        resp = self.client.post(self.url, {'items': [{'mpn': self.a.id}]}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_duplicate_within_batch_rejected_and_nothing_written(self):
        resp = self.client.post(self.url, {'items': [{'mpn': self.b.id}, {'mpn': self.a.id},
                                                     {'mpn': self.a.id}]}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(PalletMPN.objects.count(), 0)

    def test_negative_qty_rejected(self):
        resp = self.client.post(self.url, {'items': [{'mpn': self.a.id, 'board_qty': -1}]}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_non_numeric_qty_rejected(self):
        resp = self.client.post(self.url, {'items': [{'mpn': self.a.id, 'board_qty': 'ten'}]}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_unknown_mpn_rejected(self):
        resp = self.client.post(self.url, {'items': [{'mpn': 99999}]}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_empty_items_rejected(self):
        self.assertEqual(self.client.post(self.url, {'items': []}, format='json').status_code, 400)

    def test_same_mpn_allowed_on_another_pallet(self):
        PalletMPN.objects.create(pallet=self.p2, mpn=self.a, board_qty=18)
        resp = self.client.post(self.url, {'items': [{'mpn': self.a.id, 'board_qty': 20}]}, format='json')
        self.assertEqual(resp.status_code, 201)

    def test_update_qty(self):
        row = PalletMPN.objects.create(pallet=self.p1, mpn=self.a, board_qty=20)
        resp = self.client.put(f'{self.url}{row.id}/', {'board_qty': 25}, format='json')
        self.assertEqual(resp.status_code, 200)
        row.refresh_from_db()
        self.assertEqual(row.board_qty, 25)
        self.assertEqual(row.mpn_id, self.a.id)

    def test_update_on_wrong_pallet_404(self):
        row = PalletMPN.objects.create(pallet=self.p1, mpn=self.a)
        resp = self.client.put(f'/product/pallets/{self.p2.id}/mpns/{row.id}/', {'board_qty': 1}, format='json')
        self.assertEqual(resp.status_code, 404)

    def test_delete_unused(self):
        row = PalletMPN.objects.create(pallet=self.p1, mpn=self.a)
        self.assertEqual(self.client.delete(f'{self.url}{row.id}/').status_code, 204)
        self.assertFalse(PalletMPN.objects.exists())

    def test_delete_blocked_when_checklist_uses_it(self):
        row = PalletMPN.objects.create(pallet=self.p1, mpn=self.a)
        chip = Chip.objects.create(mpn=self.a, chip_mpn='X1')
        Checklist.objects.create(pallet=self.p1, barcode='b-1', chip=chip)
        resp = self.client.delete(f'{self.url}{row.id}/')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('1 checklist', resp.json()['error'])
        self.assertTrue(PalletMPN.objects.filter(pk=row.pk).exists())

    def test_chip_options_only_this_pallets_mpns(self):
        brand = ChipBrand.objects.create(name='Broadcom')
        Chip.objects.create(mpn=self.a, brand=brand, chip_mpn='BCM56960B1KFSBG')
        Chip.objects.create(mpn=self.b, chip_mpn='OTHER')
        PalletMPN.objects.create(pallet=self.p1, mpn=self.a)
        PalletMPN.objects.create(pallet=self.p2, mpn=self.b)
        data = self.client.get(f'/product/pallets/{self.p1.id}/chip-options/').json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]['mpn_name'], 'DCS-7060CX-32S')
        self.assertEqual(data[0]['chips'][0]['brand_name'], 'Broadcom')
        self.assertEqual(data[0]['chips'][0]['chip_mpn'], 'BCM56960B1KFSBG')

    def test_so_pallet_mpns(self):
        Chip.objects.create(mpn=self.a, chip_mpn='X1')
        PalletMPN.objects.create(pallet=self.p1, mpn=self.a, board_qty=20)
        PalletMPN.objects.create(pallet=self.p2, mpn=self.a, board_qty=18)
        data = self.client.get(f'/product/sos/{self.so.id}/pallet-mpns/').json()
        self.assertEqual(sorted(r['board_qty'] for r in data), [18, 20])
        self.assertEqual(data[0]['mpn']['name'], 'DCS-7060CX-32S')
        self.assertIn('cutboard_cost', data[0]['mpn'])
        self.assertEqual(data[0]['chips'][0]['chip_mpn'], 'X1')


class ChecklistChipApiTests(TestCase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.so, (self.p24, self.p2) = make_so_with_pallets()
        self.board = MPN.objects.create(name='DCS-7060CX-32S')
        self.chip = Chip.objects.create(mpn=self.board, brand=ChipBrand.objects.create(name='Broadcom'),
                                        chip_mpn='BCM56960B1KFSBG')
        PalletMPN.objects.create(pallet=self.p24, mpn=self.board, board_qty=25)
        self.row = Checklist.objects.create(pallet=self.p24, barcode='S05-000617-LP1-1')
        self.url = f'/product/pallets/{self.p24.id}/checklists/{self.row.id}/'

    def test_pick_chip_and_qty(self):
        resp = self.client.put(self.url, {'chip': self.chip.id, 'qty': 40}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual((resp.json()['brand'], resp.json()['model'], resp.json()['qty'], resp.json()['chip']),
                         ('Broadcom', 'BCM56960B1KFSBG', 40, self.chip.id))

    def test_client_text_is_overridden_by_chip(self):
        resp = self.client.put(self.url, {'chip': self.chip.id, 'brand': 'Junk', 'model': 'Junk'}, format='json')
        self.assertEqual(resp.json()['brand'], 'Broadcom')

    def test_chip_from_another_pallets_mpn_rejected(self):
        other = MPN.objects.create(name='MPN2')
        PalletMPN.objects.create(pallet=self.p2, mpn=other)
        foreign = Chip.objects.create(mpn=other, chip_mpn='OTHER')
        resp = self.client.put(self.url, {'chip': foreign.id}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('chip', resp.json())

    def test_text_only_edit_still_works(self):
        """Sales Orders keeps free-text checklist editing."""
        resp = self.client.put(self.url, {'brand': 'Dell', 'model': 'OptiPlex', 'qty': 3}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.row.refresh_from_db()
        self.assertEqual((self.row.brand, self.row.model, self.row.chip_id), ('Dell', 'OptiPlex', None))

    def test_web_create_with_chip(self):
        resp = self.client.post(f'/product/pallets/{self.p24.id}/checklists/',
                                {'items': [{'chip': self.chip.id, 'qty': 40}] * 2}, format='json')
        self.assertEqual(resp.status_code, 201)
        self.assertEqual([r['brand'] for r in resp.json()], ['Broadcom', 'Broadcom'])
        self.assertEqual(Checklist.objects.filter(chip=self.chip).count(), 2)

    def test_web_create_with_foreign_chip_rejected(self):
        foreign = Chip.objects.create(mpn=MPN.objects.create(name='X'), chip_mpn='X1')
        resp = self.client.post(f'/product/pallets/{self.p24.id}/checklists/',
                                {'items': [{'chip': foreign.id}]}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Checklist.objects.count(), 1)

    def test_chip_delete_blocked_when_referenced(self):
        Checklist.objects.filter(pk=self.row.pk).update(chip=self.chip)
        resp = self.client.delete(f'/product/mpns/{self.board.id}/chips/{self.chip.id}/')
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(Chip.objects.filter(pk=self.chip.pk).exists())

    @override_settings(SCANNER_API_KEY='k')
    def test_scanner_bulk_ignores_chip(self):
        resp = self.client.post(f'/product/scanner/pallets/{self.p24.id}/checklists/bulk/',
                                {'items': [{'brand': 'B', 'model': 'M', 'chip': self.chip.id}]},
                                format='json', HTTP_X_API_KEY='k')
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Checklist.objects.filter(chip=self.chip).exists())


class BoardRemovedTests(TestCase):
    def test_board_routes_gone(self):
        from django.urls import resolve, Resolver404
        for path in ('/product/sos/1/boards/', '/product/sos/1/boards/bulk/', '/product/boards/1/',
                     '/product/boards/1/photo/', '/product/boards/1/chips/', '/product/scanner/boards/1/photo/'):
            with self.assertRaises(Resolver404, msg=path):
                resolve(path)

    @override_settings(SCANNER_API_KEY='k')
    def test_board_inbound_action_gone(self):
        from rest_framework.test import APIClient
        so, _ = make_so_with_pallets(1)
        resp = APIClient().post('/product/scanner/', {'action': 'board_inbound', 'so_number': so.so_number,
                                                     'barcode': 'X'}, format='json', HTTP_X_API_KEY='k')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Unknown action', resp.json()['error'])


class ChecklistFollowsChipTests(TestCase):
    """Checklist brand/model text tracks later edits to its chip and the chip's brand."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        _, (self.p, _) = make_so_with_pallets()
        self.mpn = MPN.objects.create(name='SP#0WW9TT')
        self.brand = ChipBrand.objects.create(name='ASPEED')
        self.chip = Chip.objects.create(mpn=self.mpn, brand=self.brand, chip_mpn='AST1050')
        PalletMPN.objects.create(pallet=self.p, mpn=self.mpn, board_qty=10)
        self.line = Checklist.objects.create(pallet=self.p, barcode='b-1', chip=self.chip,
                                             brand='ASPEED', model='AST1050', qty=20)
        self.free = Checklist.objects.create(pallet=self.p, barcode='b-2', brand='ASPEED', model='AST1050')

    def test_renaming_chip_mpn_updates_linked_lines(self):
        resp = self.client.put(f'/product/mpns/{self.mpn.id}/chips/{self.chip.id}/',
                               {'chip_mpn': 'AST1050G'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.line.refresh_from_db()
        self.assertEqual((self.line.brand, self.line.model, self.line.qty), ('ASPEED', 'AST1050G', 20))

    def test_changing_chip_brand_updates_linked_lines(self):
        other = ChipBrand.objects.create(name='Broadcom')
        self.client.put(f'/product/mpns/{self.mpn.id}/chips/{self.chip.id}/', {'brand': other.id}, format='json')
        self.line.refresh_from_db()
        self.assertEqual(self.line.brand, 'Broadcom')

    def test_renaming_a_brand_updates_linked_lines(self):
        resp = self.client.put(f'/product/chipbrands/{self.brand.id}/', {'name': 'Aspeed Tech'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.line.refresh_from_db()
        self.assertEqual(self.line.brand, 'Aspeed Tech')

    def test_free_text_lines_are_left_alone(self):
        self.client.put(f'/product/mpns/{self.mpn.id}/chips/{self.chip.id}/', {'chip_mpn': 'AST1050G'}, format='json')
        self.client.put(f'/product/chipbrands/{self.brand.id}/', {'name': 'Aspeed Tech'}, format='json')
        self.free.refresh_from_db()
        self.assertEqual((self.free.brand, self.free.model), ('ASPEED', 'AST1050'))


class ChecklistBulkChipQueryTests(TestCase):
    """Adding many lines with the same chip must not look the chip up once per line."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        _, (self.p, _) = make_so_with_pallets()
        mpn = MPN.objects.create(name='A')
        self.chip = Chip.objects.create(mpn=mpn, chip_mpn='X1')
        PalletMPN.objects.create(pallet=self.p, mpn=mpn)

    def _queries_for(self, n):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.post(f'/product/pallets/{self.p.id}/checklists/',
                                    {'items': [{'chip': self.chip.id, 'qty': 1}] * n}, format='json')
        self.assertEqual(resp.status_code, 201)
        return len(ctx.captured_queries)

    def test_chip_lookup_is_not_per_line(self):
        small, large = self._queries_for(2), self._queries_for(52)
        # One INSERT per extra line is inherent; anything above that is a per-line lookup.
        self.assertLessEqual(large - small, 50)


class MpnBoardsBySoTests(TestCase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.mpn = MPN.objects.create(name='SP#0WW9TT')
        other = MPN.objects.create(name='OTHER')
        self.so1, (a, b) = make_so_with_pallets(2, so_number='SO-NEW')
        self.so1.inbound_date = date(2026, 9, 1); self.so1.save()
        self.so2, (c,) = make_so_with_pallets(1, so_number='SO-OLD')
        self.so2.inbound_date = date(2026, 8, 1); self.so2.save()
        PalletMPN.objects.create(pallet=a, mpn=self.mpn, board_qty=20)
        PalletMPN.objects.create(pallet=b, mpn=self.mpn, board_qty=None)   # blank counts 0
        PalletMPN.objects.create(pallet=c, mpn=self.mpn, board_qty=7)
        PalletMPN.objects.create(pallet=c, mpn=other, board_qty=99)        # other MPN ignored
        self.url = f'/product/mpns/{self.mpn.id}/boards-by-so/'

    def test_one_row_per_so_newest_first(self):
        data = self.client.get(self.url).json()
        self.assertEqual(data['total'], 27)
        self.assertEqual([(r['so_number'], r['pallet_count'], r['board_qty']) for r in data['sos']],
                         [('SO-NEW', 2, 20), ('SO-OLD', 1, 7)])
        row = data['sos'][0]
        self.assertEqual((row['so_id'], row['inbound_date'], row['vendor_name']),
                         (self.so1.id, '2026-09-01', 'MSFT'))

    def test_first_pallet_holding_the_mpn(self):
        _, (x,) = make_so_with_pallets(1, so_number='SO-X')
        late = Pallet.objects.create(so=x.so, pallet_seq=5, qty=1)
        PalletMPN.objects.create(pallet=late, mpn=self.mpn, board_qty=3)   # pallet #1 lacks it
        rows = {r['so_number']: r for r in self.client.get(self.url).json()['sos']}
        self.assertEqual(rows['SO-X']['first_pallet_id'], late.id)
        self.assertEqual(rows['SO-OLD']['first_pallet_id'], self.so2.pallets.get().id)

    def test_total_matches_mpn_board_count(self):
        data = self.client.get(self.url).json()
        self.assertEqual(data['total'], self.client.get(f'/product/mpns/{self.mpn.id}/').json()['board_count'])

    def test_unused_mpn_is_empty(self):
        m = MPN.objects.create(name='UNUSED')
        data = self.client.get(f'/product/mpns/{m.id}/boards-by-so/').json()
        self.assertEqual((data['total'], data['sos']), (0, []))


class PalletNgTests(TestCase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.so, (self.p, self.p2) = make_so_with_pallets()
        self.mpn = MPN.objects.create(name='SP#0WW9TT')
        self.slk = Chip.objects.create(mpn=self.mpn, chip_mpn='SLKM8', brand=ChipBrand.objects.create(name='intel'))
        self.ast = Chip.objects.create(mpn=self.mpn, chip_mpn='AST1050')
        self.row = PalletMPN.objects.create(pallet=self.p, mpn=self.mpn, board_qty=10)
        self.url = f'/product/pallets/{self.p.id}/ng/'

    def test_get_lists_pallet_chips_with_zero(self):
        data = self.client.get(self.url).json()
        self.assertEqual(data[0]['mpn_name'], 'SP#0WW9TT')
        self.assertEqual({c['chip_mpn']: c['qty'] for c in data[0]['chips']}, {'SLKM8': 0, 'AST1050': 0})

    def test_put_is_read_only(self):
        """NG is edited on the checklist now; the pallet NG endpoint is GET-only."""
        resp = self.client.put(self.url, {'items': [{'chip': self.slk.id, 'qty': 19}]}, format='json')
        self.assertEqual(resp.status_code, 405)
        self.assertFalse(PalletChipNG.objects.exists())

    def test_pallet_api_shows_ng_total(self):
        PalletChipNG.objects.create(pallet=self.p, chip=self.slk, qty=19)
        PalletChipNG.objects.create(pallet=self.p, chip=self.ast, qty=2)
        p = next(x for x in self.client.get(f'/product/sos/{self.so.id}/').json()['pallets'] if x['id'] == self.p.id)
        self.assertEqual(p['ng_qty'], 21)

    def test_mpn_removal_blocked_by_ng(self):
        PalletChipNG.objects.create(pallet=self.p, chip=self.slk, qty=1)
        resp = self.client.delete(f'/product/pallets/{self.p.id}/mpns/{self.row.id}/')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('NG', resp.json()['error'])

    def test_chip_delete_blocked_by_ng(self):
        PalletChipNG.objects.create(pallet=self.p, chip=self.slk, qty=1)
        resp = self.client.delete(f'/product/mpns/{self.mpn.id}/chips/{self.slk.id}/')
        self.assertEqual(resp.status_code, 400)


class ChecklistNgTests(TestCase):
    """NG is owned by checklist lines: flagging a line NG drives the pallet's per-chip NG."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.so, (self.p, self.p2) = make_so_with_pallets()
        self.mpn = MPN.objects.create(name='M')
        self.chip = Chip.objects.create(mpn=self.mpn, chip_mpn='MT27528A0FCCR-FV',
                                        brand=ChipBrand.objects.create(name='Mellanox'))
        PalletMPN.objects.create(pallet=self.p, mpn=self.mpn, board_qty=7008)
        # Two lines for the SAME chip — the case per-chip editing could not express.
        self.good = Checklist.objects.create(pallet=self.p, barcode='S-1-1', chip=self.chip,
                                             brand='Mellanox', model='MT27528A0FCCR-FV', qty=6950)
        self.ngrow = Checklist.objects.create(pallet=self.p, barcode='S-1-2', chip=self.chip,
                                              brand='Mellanox', model='MT27528A0FCCR-FV', qty=58)
        self.url = lambda row: f'/product/pallets/{self.p.id}/checklists/{row.id}/'

    def _pallet_ng_qty(self):
        p = next(x for x in self.client.get(f'/product/sos/{self.so.id}/').json()['pallets']
                 if x['id'] == self.p.id)
        return p['ng_qty']

    def test_flagging_a_line_ng_sets_pallet_ng(self):
        resp = self.client.put(self.url(self.ngrow), {'is_ng': True}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['is_ng'])
        self.assertEqual(PalletChipNG.objects.get(pallet=self.p, chip=self.chip).qty, 58)
        self.assertEqual(self._pallet_ng_qty(), 58)

    def test_two_lines_of_one_chip_sum(self):
        self.client.put(self.url(self.good), {'is_ng': True}, format='json')
        self.client.put(self.url(self.ngrow), {'is_ng': True}, format='json')
        self.assertEqual(PalletChipNG.objects.get(pallet=self.p, chip=self.chip).qty, 6950 + 58)

    def test_unflagging_clears_pallet_ng(self):
        self.client.put(self.url(self.ngrow), {'is_ng': True}, format='json')
        self.client.put(self.url(self.ngrow), {'is_ng': False}, format='json')
        self.assertFalse(PalletChipNG.objects.filter(pallet=self.p, chip=self.chip).exists())
        self.assertEqual(self._pallet_ng_qty(), 0)

    def test_changing_qty_recomputes(self):
        self.client.put(self.url(self.ngrow), {'is_ng': True}, format='json')
        self.client.put(self.url(self.ngrow), {'qty': 60}, format='json')
        self.assertEqual(PalletChipNG.objects.get(pallet=self.p, chip=self.chip).qty, 60)

    def test_deleting_an_ng_line_recomputes(self):
        self.client.put(self.url(self.good), {'is_ng': True}, format='json')
        self.client.put(self.url(self.ngrow), {'is_ng': True}, format='json')
        self.client.delete(self.url(self.ngrow))
        self.assertEqual(PalletChipNG.objects.get(pallet=self.p, chip=self.chip).qty, 6950)

    def test_read_only_pallet_ng_view_reflects_it(self):
        self.client.put(self.url(self.ngrow), {'is_ng': True}, format='json')
        data = self.client.get(f'/product/pallets/{self.p.id}/ng/').json()
        qty = {c['chip_mpn']: c['qty'] for g in data for c in g['chips']}
        self.assertEqual(qty['MT27528A0FCCR-FV'], 58)

    def test_inventory_export_reflects_checklist_ng(self):
        self.client.put(self.url(self.ngrow), {'is_ng': True}, format='json')
        rows = self.client.get(f'/product/sos/{self.so.id}/inventory/').json()
        ng = [r for r in rows if r['kind'] == 'ng']
        self.assertEqual([(r['chip_mpn'], r['qty']) for r in ng], [('MT27528A0FCCR-FV', 58)])

    def test_ng_line_is_not_double_counted_in_inventory(self):
        """A flagged line is failed stock only: it drops out of the good checklist rows and
        shows once as the aggregated NG row, so good + failed don't count its qty twice."""
        self.client.put(self.url(self.ngrow), {'is_ng': True}, format='json')
        rows = self.client.get(f'/product/sos/{self.so.id}/inventory/').json()
        uids = [r['container_uid'] for r in rows]
        self.assertNotIn(self.ngrow.barcode, uids)    # the NG line is not a good checklist row
        self.assertIn(self.good.barcode, uids)        # the good line still is
        good = [r for r in rows if r['kind'] == 'checklist' and r['chip_mpn'] == 'MT27528A0FCCR-FV']
        self.assertEqual(sum(r['qty'] for r in good), 6950)   # good excludes the 58 NG

    def test_changing_a_lines_chip_moves_the_ng(self):
        chip2 = Chip.objects.create(mpn=self.mpn, chip_mpn='OTHER')
        self.client.put(self.url(self.ngrow), {'is_ng': True}, format='json')
        self.client.put(self.url(self.ngrow), {'chip': chip2.id}, format='json')
        self.assertFalse(PalletChipNG.objects.filter(pallet=self.p, chip=self.chip).exists())
        self.assertEqual(PalletChipNG.objects.get(pallet=self.p, chip=chip2).qty, 58)


class SoInventoryTests(TestCase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.so, (self.p1, self.p2) = make_so_with_pallets()
        self.p1.gateload_number = '7'; self.p1.save()
        mpn = MPN.objects.create(name='M')
        self.slk = Chip.objects.create(mpn=mpn, chip_mpn='SLKM8', processed_type='harvested', packaging_type='tray')
        PalletMPN.objects.create(pallet=self.p1, mpn=mpn)
        Checklist.objects.create(pallet=self.p1, barcode='S-1-1', chip=self.slk, brand='', model='SLKM8', qty=331)
        Checklist.objects.create(pallet=self.p1, barcode='S-1-2')                      # not filled in yet
        PalletChipNG.objects.create(pallet=self.p1, chip=self.slk, qty=19)
        Checklist.objects.create(pallet=self.p2, barcode='S-2-1', brand='Dell', model='X9', qty=4)  # free text

    def test_rows_in_order(self):
        rows = self.client.get(f'/product/sos/{self.so.id}/inventory/').json()
        got = [(r['pallet_label'], r['kind'], r['container_uid'], r['chip_mpn'], r['processed_type'],
                r['packaging_type'], r['qty']) for r in rows]
        self.assertEqual(got, [
            ('7', 'checklist', 'S-1-1', 'SLKM8', 'Harvested', 'tray', 331),
            ('7', 'checklist', 'S-1-2', '', '', '', None),
            ('7', 'ng', 'NG', 'SLKM8', 'Harvested', 'tray', 19),
            ('2', 'checklist', 'S-2-1', 'X9', '', '', 4),
        ])

    def test_rows_carry_brand_and_checklist_date(self):
        rows = self.client.get(f'/product/sos/{self.so.id}/inventory/').json()
        by_uid = {r['container_uid']: r for r in rows}
        self.assertEqual(by_uid['S-2-1']['brand'], 'Dell')                 # free-text line keeps its brand
        self.assertEqual(by_uid['S-1-1']['date'], Checklist.objects.get(barcode='S-1-1').created_at.date().isoformat())
        self.assertIsNone(by_uid['NG']['date'])


class SoTantalumTests(TestCase):
    """Tantalum is weighed once per SO (pounds), not per pallet."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.so, _ = make_so_with_pallets()

    def test_so_api_reads_and_writes_weight_and_unit(self):
        r = self.client.put(f'/product/sos/{self.so.id}/', {'tantalum_weight': '2268', 'tantalum_unit': 'g'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        so = self.client.get(f'/product/sos/{self.so.id}/').json()
        self.assertEqual((so['tantalum_weight'], so['tantalum_unit']), ('2268.00', 'g'))

    def test_blank_weight_defaults_to_pounds(self):
        so = self.client.get(f'/product/sos/{self.so.id}/').json()
        self.assertEqual((so['tantalum_weight'], so['tantalum_unit']), (None, 'lb'))

    def test_unknown_unit_rejected(self):
        r = self.client.put(f'/product/sos/{self.so.id}/', {'tantalum_unit': 'kg'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_pallet_has_no_tantalum_field(self):
        pallet = self.client.get(f'/product/sos/{self.so.id}/').json()['pallets'][0]
        self.assertNotIn('tantalum_wt', pallet)

    def test_inventory_has_no_tantalum_rows(self):
        self.so.tantalum_weight = '5'; self.so.save()
        rows = self.client.get(f'/product/sos/{self.so.id}/inventory/').json()
        self.assertEqual([r for r in rows if r['kind'] == 'tantalum'], [])


class PalletChipsPerBoardAutoTests(TestCase):
    """A pallet's chips/board counts only the BOM chips its checklist (or NG) names."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.so, (self.p, self.p2) = make_so_with_pallets()
        self.mpn = MPN.objects.create(name='SP#0WW9TT')
        self.slk = Chip.objects.create(mpn=self.mpn, chip_mpn='SLKM8')
        self.ast = Chip.objects.create(mpn=self.mpn, chip_mpn='AST1050')
        self.k4b = Chip.objects.create(mpn=self.mpn, chip_mpn='K4B1G1646G-BCH9')
        PalletMPN.objects.create(pallet=self.p, mpn=self.mpn, board_qty=208)
        PalletMPN.objects.create(pallet=self.p2, mpn=self.mpn, board_qty=10)

    def row(self, pallet):
        return self.client.get(f'/product/pallets/{pallet.id}/mpns/').json()[0]

    def test_empty_checklist_is_zero(self):
        r = self.row(self.p)
        self.assertEqual((r['chips_per_board'], r['bom_chips_per_board']), (0, 3))

    def test_counts_chips_named_in_checklist(self):
        Checklist.objects.create(pallet=self.p, barcode='b-1', chip=self.slk, model='SLKM8', qty=275)
        Checklist.objects.create(pallet=self.p, barcode='b-2', chip=self.k4b, model='K4B1G1646G-BCH9', qty=196)
        r = self.row(self.p)
        self.assertEqual(r['chips_per_board'], 2)
        self.assertEqual({c['chip_mpn']: c['present'] for c in r['chips']},
                         {'SLKM8': True, 'AST1050': False, 'K4B1G1646G-BCH9': True})
        self.assertEqual(self.row(self.p2)['chips_per_board'], 0)   # other pallet unaffected

    def test_same_part_from_another_boards_chip_row_counts(self):
        """The flat dropdown may link a line to another MPN's copy of the same part."""
        other = Chip.objects.create(mpn=MPN.objects.create(name='SP#123456-789'), chip_mpn='slkm8 ')
        Checklist.objects.create(pallet=self.p, barcode='b-1', chip=other, model='SLKM8', qty=5)
        self.assertEqual(self.row(self.p)['chips_per_board'], 1)

    def test_free_text_line_counts_by_model(self):
        Checklist.objects.create(pallet=self.p, barcode='b-1', brand='Intel', model='SLKM8', qty=5)
        self.assertEqual(self.row(self.p)['chips_per_board'], 1)

    def test_ng_only_chip_counts(self):
        PalletChipNG.objects.create(pallet=self.p, chip=self.ast, qty=3)
        self.assertEqual(self.row(self.p)['chips_per_board'], 1)

    def test_export_rows_carry_present_chips(self):
        Checklist.objects.create(pallet=self.p, barcode='b-1', chip=self.slk, model='SLKM8', qty=1)
        rows = {r['pallet']: r for r in self.client.get(f'/product/sos/{self.so.id}/pallet-mpns/').json()}
        self.assertEqual(rows[self.p.id]['present_chip_ids'], [self.slk.id])
        self.assertEqual(rows[self.p2.id]['present_chip_ids'], [])

    def test_pickers_list_the_whole_bom(self):
        opts = self.client.get(f'/product/pallets/{self.p.id}/chip-options/').json()
        self.assertEqual(len(opts[0]['chips']), 3)


class ChipCatalogTests(TestCase):
    """GET /product/chips/catalog/: one entry per distinct part number, for the chip MPN picker."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        samsung = ChipBrand.objects.create(name='Samsung')
        a, b = MPN.objects.create(name='SP#0WW9TT'), MPN.objects.create(name='SP#123456-789')
        Chip.objects.create(mpn=a, chip_mpn='K4B1G1646G-BCH9', brand=samsung, chip_type='DRAM',
                            item_group='Memory', description='DDR3 1Gb', packaging_type='tray')
        Chip.objects.create(mpn=b, chip_mpn=' k4b1g1646g-bch9 ', chip_type='')        # same part, sloppier copy
        Chip.objects.create(mpn=a, chip_mpn='SLKM8', chip_type='PCH', packaging_type='bag')
        Chip.objects.create(mpn=b, chip_mpn='')                                      # no part number: skipped

    def test_one_entry_per_part_with_its_details(self):
        data = self.client.get('/product/chips/catalog/').json()
        self.assertEqual([d['chip_mpn'] for d in data], ['K4B1G1646G-BCH9', 'SLKM8'])
        k4b = data[0]
        self.assertEqual((k4b['brand_name'], k4b['chip_type'], k4b['item_group'], k4b['description']),
                         ('Samsung', 'DRAM', 'Memory', 'DDR3 1Gb'))
        self.assertEqual(data[1]['packaging_type'], 'bag')

    def test_requires_auth(self):
        from rest_framework.test import APIClient
        self.assertIn(APIClient().get('/product/chips/catalog/').status_code, (401, 403))


class VariableQtyModuleTests(TestCase):
    """A variable-qty module (RAM stick: 0, 1 or 2 per switch) is priced per piece on its own,
    so it is not a cut slot: it never divides the board's cut cost or counts in chips/board."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.mpn = MPN.objects.create(name='DCS-7060CX-32S')
        self.bcm = Chip.objects.create(mpn=self.mpn, chip_mpn='BCM56960B1KFSBG')
        self.alt = Chip.objects.create(mpn=self.mpn, chip_mpn='EP4CGX30CF23C8N')
        self.tosh = Chip.objects.create(mpn=self.mpn, chip_mpn='THGBMFG6C1LBAIL', slot_group='1G')
        self.jy = Chip.objects.create(mpn=self.mpn, chip_mpn='JY995', slot_group='1G')
        # In the DRAMs' slot group, but a module must NOT join their slot.
        self.ram = Chip.objects.create(mpn=self.mpn, chip_mpn='RAM-8G-PC3', slot_group='1G',
                                       variable_qty=True, chip_cost='0.5000')

    def test_module_is_not_a_cut_slot(self):
        self.assertEqual(self.mpn.slot_count, 3)
        self.assertEqual(self.mpn.chips_per_board, 3)

    def test_pallet_chips_per_board_skips_module(self):
        so, (p, _) = make_so_with_pallets()
        PalletMPN.objects.create(pallet=p, mpn=self.mpn, board_qty=40)
        for i, m in enumerate(['BCM56960B1KFSBG', 'JY995', 'RAM-8G-PC3']):
            Checklist.objects.create(pallet=p, barcode=f'b-{i}', model=m, qty=33)
        r = self.client.get(f'/product/pallets/{p.id}/mpns/').json()[0]
        self.assertEqual((r['chips_per_board'], r['bom_chips_per_board']), (2, 3))

    def test_api_round_trips_flag_and_unit_cost(self):
        r = self.client.get(f'/product/mpns/{self.mpn.id}/').json()
        ram = next(c for c in r['chips'] if c['chip_mpn'] == 'RAM-8G-PC3')
        self.assertEqual((ram['variable_qty'], float(ram['chip_cost'])), (True, 0.5))
        self.assertEqual(r['slot_count'], 3)

    def test_catalog_carries_module_flag_and_cost(self):
        data = {d['chip_mpn']: d for d in self.client.get('/product/chips/catalog/').json()}
        self.assertEqual((data['RAM-8G-PC3']['variable_qty'], data['RAM-8G-PC3']['chip_cost']), (True, '0.5000'))
        self.assertEqual((data['JY995']['variable_qty'], data['JY995']['chip_cost']), (False, None))


class ChecklistCheckTests(TestCase):
    """Checklist vs board qty, per chip slot: a slot's checklist pieces (NG lines included)
    should equal Σ boards × its qty per board. Pallet 05LP00081784 of S05-000617."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        _, (self.p, self.p2) = make_so_with_pallets()
        a, b = MPN.objects.create(name='SP#0WW9TT'), MPN.objects.create(name='SP#841631-001')
        Chip.objects.create(mpn=a, chip_mpn='SLKM8')
        for m in ('K4B1G1646G-BCH9', 'D9SFT', 'NT5CB64M16FP'):
            Chip.objects.create(mpn=a, chip_mpn=m, slot_group='1G')
        Chip.objects.create(mpn=b, chip_mpn='EP4CE1SF23C9LN')
        Chip.objects.create(mpn=b, chip_mpn='SLKM8')
        for m in ('D9SFT', 'NT5CB64M16FP'):
            Chip.objects.create(mpn=b, chip_mpn=m, slot_group='1G')
        self.ram = Chip.objects.create(mpn=b, chip_mpn='RAM-8G-PC3', slot_group='1G', variable_qty=True)
        PalletMPN.objects.create(pallet=self.p, mpn=a, board_qty=31)
        PalletMPN.objects.create(pallet=self.p, mpn=b, board_qty=355)
        self.n = 0

    def line(self, model, qty, **kw):
        self.n += 1
        return Checklist.objects.create(pallet=self.p, barcode=f'b-{self.n}', model=model, qty=qty, **kw)

    def fill(self, slkm8=386):
        self.line('SLKM8', slkm8)
        self.line('D9SFT', 356)
        self.line('K4B1G1646G-BCH9', 28)
        self.line('NT5CB64M16FP', 2)
        self.line('EP4CE1SF23C9LN', 355)

    def slots(self, check):
        return {s['label']: (s['expected'], s['actual'], s['status']) for s in check['slots']}

    def test_matching_checklist_is_ok(self):
        self.fill()
        c = self.p.checklist_check()
        self.assertEqual(c['status'], 'ok')
        self.assertEqual(self.slots(c), {
            'SLKM8': (386, 386, 'ok'), '1G': (386, 386, 'ok'), 'EP4CE1SF23C9LN': (355, 355, 'ok'),
        })

    def test_alternate_grouped_under_an_ungrouped_parts_name_shares_its_slot(self):
        """841631-001-X: 95 boards, SLKM8 on 74 of them, SR3HG on 21 (slot group 'SLKM8')."""
        x = MPN.objects.create(name='841631-001-X')
        Chip.objects.create(mpn=x, chip_mpn='SLKM8', slot_group='SLKM8')
        Chip.objects.create(mpn=x, chip_mpn='SR3HG', slot_group='SLKM8')
        PalletMPN.objects.create(pallet=self.p, mpn=x, board_qty=95)
        self.fill(slkm8=386 + 74)
        self.line('SR3HG', 21)
        self.assertEqual(self.slots(self.p.checklist_check())['SLKM8'], (386 + 95, 386 + 95, 'ok'))

    def test_a_board_taking_1g_or_2g_checks_both_classes_together(self):
        """841631-001-X's one memory position takes 1G (D9SFT) or 2G (H5TC2G63GFR) chips."""
        x = MPN.objects.create(name='841631-001-X')
        Chip.objects.create(mpn=x, chip_mpn='D9SFT', slot_group='1G')
        Chip.objects.create(mpn=x, chip_mpn='H5TC2G63GFR', slot_group='2G')
        PalletMPN.objects.create(pallet=self.p, mpn=x, board_qty=95)
        self.assertEqual(x.slot_count, 1)
        self.fill()
        self.line('D9SFT', 72)
        self.line('H5TC2G63GFR', 23)
        c = self.p.checklist_check()
        self.assertEqual(c['status'], 'ok', c)
        self.assertEqual(self.slots(c)['1G/2G'], (386 + 95, 386 + 95, 'ok'))

    def test_a_2g_board_beside_a_1g_board_is_checked_on_its_own(self):
        y = MPN.objects.create(name='2G-ONLY')
        Chip.objects.create(mpn=y, chip_mpn='H5TC2G63GFR', slot_group='2G')
        PalletMPN.objects.create(pallet=self.p, mpn=y, board_qty=10)
        self.fill()
        self.line('H5TC2G63GFR', 10)
        s = self.slots(self.p.checklist_check())
        self.assertEqual((s['1G'], s['2G']), ((386, 386, 'ok'), (10, 10, 'ok')))

    def test_a_catch_all_board_listing_the_part_does_not_skip_its_check(self):
        """DEVICE-MIXED (all variable-qty) also lists D9SFT: on 841631-001 it is still a 1G chip."""
        mixed = MPN.objects.create(name='DEVICE-MIXED')
        Chip.objects.create(mpn=mixed, chip_mpn='D9SFT', variable_qty=True)
        Chip.objects.create(mpn=mixed, chip_mpn='MT27528A0FCCR-FV', variable_qty=True)
        PalletMPN.objects.create(pallet=self.p, mpn=mixed, board_qty=None)
        self.fill()
        self.line('MT27528A0FCCR-FV', 5)
        c = self.p.checklist_check()
        self.assertEqual(self.slots(c)['1G'], (386, 386, 'ok'))
        self.assertEqual(c['modules'], [{'label': 'MT27528A0FCCR-FV', 'actual': 5}])
        Checklist.objects.filter(pallet=self.p, model='D9SFT').update(qty=300)
        self.assertEqual(self.p.checklist_check()['status'], 'mismatch')

    def test_short_slot_is_a_mismatch(self):
        self.fill(slkm8=380)
        c = self.p.checklist_check()
        self.assertEqual(c['status'], 'mismatch')
        self.assertEqual(self.slots(c)['SLKM8'], (386, 380, 'mismatch'))

    def test_ng_lines_count_toward_the_slot(self):
        self.fill(slkm8=380)
        self.line('SLKM8', 6, is_ng=True)
        self.assertEqual(self.p.checklist_check()['status'], 'ok')

    def test_slot_missing_from_checklist_is_absent_not_mismatch(self):
        """A batch without a chip (no line for it at all) is not an error."""
        self.line('SLKM8', 386)
        c = self.p.checklist_check()
        self.assertEqual(c['status'], 'ok')
        self.assertEqual(self.slots(c)['1G'], (386, 0, 'absent'))

    def test_blank_qty_is_incomplete(self):
        self.fill()
        self.line('D9SFT', None)
        self.assertEqual(self.p.checklist_check()['status'], 'incomplete')

    def test_part_in_no_bom_is_a_mismatch(self):
        self.fill()
        self.line('SLKM9', 5)
        c = self.p.checklist_check()
        self.assertEqual(c['status'], 'mismatch')
        self.assertEqual(c['unmatched'], [{'model': 'SLKM9', 'qty': 5}])

    def test_module_is_listed_not_checked(self):
        self.fill()
        self.line('RAM-8G-PC3', 33)
        c = self.p.checklist_check()
        self.assertEqual(c['status'], 'ok')
        self.assertEqual(c['modules'], [{'label': 'RAM-8G-PC3', 'actual': 33}])

    def test_no_checklist_is_none(self):
        self.assertEqual(self.p.checklist_check()['status'], 'none')
        self.assertEqual(self.p2.checklist_check()['status'], 'none')   # no boards either

    def test_api_detail_and_pallet_status(self):
        self.fill(slkm8=380)
        r = self.client.get(f'/product/pallets/{self.p.id}/checklist-check/').json()
        self.assertEqual(r['status'], 'mismatch')
        so = self.p.so_id
        pallets = {x['id']: x for x in self.client.get(f'/product/sos/{so}/').json()['pallets']}
        self.assertEqual(pallets[self.p.id]['checklist_status'], 'mismatch')
        self.assertEqual(pallets[self.p2.id]['checklist_status'], 'none')

    def test_pallet_api_counts_lines_without_qty(self):
        self.fill()
        self.line('D9SFT', None)
        self.line('', None)
        pallets = {x['id']: x for x in self.client.get(f'/product/sos/{self.p.so_id}/').json()['pallets']}
        self.assertEqual((pallets[self.p.id]['checklist_count'], pallets[self.p.id]['checklist_unfilled']), (7, 2))
        self.assertEqual((pallets[self.p2.id]['checklist_count'], pallets[self.p2.id]['checklist_unfilled']), (0, 0))

    def test_so_detail_query_count_does_not_grow_per_pallet(self):
        self.fill()
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        url = f'/product/sos/{self.p.so_id}/'
        with CaptureQueriesContext(connection) as two:
            self.client.get(url)
        _, more = make_so_with_pallets(n=1, so_number='OTHER')   # unrelated SO
        for i in range(3, 8):
            p = Pallet.objects.create(so=self.p.so, pallet_seq=i, qty=1)
            PalletMPN.objects.create(pallet=p, mpn=MPN.objects.get(name='SP#0WW9TT'), board_qty=1)
            Checklist.objects.create(pallet=p, barcode=f'x-{i}', model='SLKM8', qty=1)
        with CaptureQueriesContext(connection) as seven:
            self.client.get(url)
        self.assertLessEqual(len(seven), len(two) + 5 * 3)   # boxes/checklist counts stay per pallet


class SoOutboundTests(TestCase):
    """POST sos/<id>/outbound/ — one-shot 出庫: date + every pallet's out gross weight."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        vendor = Vendor.objects.create(name='MSFT')
        self.so = SO.objects.create(so_number='S06-1', vendor=vendor, inbound_date=date(2026, 11, 1))
        self.p1 = Pallet.objects.create(so=self.so, pallet_seq=1, gateload_number='1', qty=1)
        self.p2 = Pallet.objects.create(so=self.so, pallet_seq=2, gateload_number='2', qty=1)
        self.url = f'/product/sos/{self.so.pk}/outbound/'

    def post(self, body):
        return self.client.post(self.url, body, format='json')

    def test_saves_date_gross_and_net(self):
        resp = self.post({'outbound_date': '2026-11-04', 'pallets': [
            {'id': self.p1.pk, 'out_weight_gross': '1100'},
            {'id': self.p2.pk, 'out_weight_gross': '838.5'},
        ]})
        self.assertEqual(resp.status_code, 200)
        self.so.refresh_from_db(); self.p1.refresh_from_db(); self.p2.refresh_from_db()
        self.assertEqual(self.so.outbound_date, date(2026, 11, 4))
        self.assertEqual(str(self.p1.out_weight_gross), '1100.00')
        self.assertEqual(str(self.p1.out_weight_net), '1025.00')
        self.assertEqual(str(self.p2.out_weight_net), '763.50')

    def test_net_never_negative(self):
        self.post({'outbound_date': '2026-11-04', 'pallets': [
            {'id': self.p1.pk, 'out_weight_gross': '50'},
            {'id': self.p2.pk, 'out_weight_gross': '100'},
        ]})
        self.p1.refresh_from_db()
        self.assertEqual(str(self.p1.out_weight_net), '0.00')

    def test_missing_pallet_rejected_and_nothing_saved(self):
        resp = self.post({'outbound_date': '2026-11-04', 'pallets': [
            {'id': self.p1.pk, 'out_weight_gross': '1100'},
        ]})
        self.assertEqual(resp.status_code, 400)
        self.so.refresh_from_db(); self.p1.refresh_from_db()
        self.assertIsNone(self.so.outbound_date)
        self.assertIsNone(self.p1.out_weight_gross)

    def test_blank_or_zero_gross_rejected(self):
        for bad in ['', '0', '-5', 'abc', None]:
            resp = self.post({'outbound_date': '2026-11-04', 'pallets': [
                {'id': self.p1.pk, 'out_weight_gross': '1100'},
                {'id': self.p2.pk, 'out_weight_gross': bad},
            ]})
            self.assertEqual(resp.status_code, 400, bad)
        self.p1.refresh_from_db()
        self.assertIsNone(self.p1.out_weight_gross)

    def test_date_required(self):
        resp = self.post({'outbound_date': '', 'pallets': [
            {'id': self.p1.pk, 'out_weight_gross': '1100'},
            {'id': self.p2.pk, 'out_weight_gross': '900'},
        ]})
        self.assertEqual(resp.status_code, 400)

    def test_pallet_of_another_so_rejected(self):
        other = SO.objects.create(so_number='S06-2', vendor=self.so.vendor, inbound_date=date(2026, 11, 1))
        foreign = Pallet.objects.create(so=other, pallet_seq=1, qty=1)
        resp = self.post({'outbound_date': '2026-11-04', 'pallets': [
            {'id': self.p1.pk, 'out_weight_gross': '1100'},
            {'id': self.p2.pk, 'out_weight_gross': '900'},
            {'id': foreign.pk, 'out_weight_gross': '900'},
        ]})
        self.assertEqual(resp.status_code, 400)
        foreign.refresh_from_db()
        self.assertIsNone(foreign.out_weight_gross)

    def test_missing_so_404(self):
        resp = self.client.post('/product/sos/999999/outbound/', {}, format='json')
        self.assertEqual(resp.status_code, 404)


class SwitchGroupModelTests(TestCase):
    """SO.switch_group: the order's Network Switch pallets are one group, its 清單 on the first."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=get_user_model().objects.create_user(username='u', password='p'))
        self.so, ps = make_so_with_pallets(4)
        for p, mt in zip(ps, ('PCB1', 'Network Switch', 'switch', 'NETWORK-SWITCH')):
            p.material_type = mt
            p.save()
        self.p1, self.p2, self.p3, self.p4 = ps

    def fill(self, pallet, n=1):
        bc = pallet.compose_barcode()
        Checklist.objects.create(pallet=pallet, barcode=f'{bc}-{n}', model='BCM56960B1KFSBG', qty=5)

    def test_switch_pallets_by_material_type_and_anchor_is_lowest_seq(self):
        self.assertEqual(self.so.switch_pallets(), [])
        self.assertIsNone(self.so.switch_anchor())
        self.so.switch_group = True
        self.so.save()
        self.assertEqual([p.pallet_seq for p in self.so.switch_pallets()], [2, 3, 4])
        self.assertEqual(self.so.switch_anchor(), self.p2)
        self.assertTrue(self.p3.is_switch)
        self.assertFalse(self.p1.is_switch)

    def test_flag_on_without_switch_pallets_has_no_anchor(self):
        so, _ = make_so_with_pallets(2, so_number='S05-BOARDS')
        so.switch_group = True
        so.save()
        self.assertEqual(so.switch_pallets(), [])
        self.assertIsNone(so.switch_anchor())

    def test_switch_mpn_exists_after_migration(self):
        self.assertTrue(MPN.objects.filter(name='NETWORK-SWITCH-MIXED').exists())
        self.assertEqual(MPN.switch_mpn().id, MPN.switch_mpn().id)

    def test_turning_flag_on_refused_when_lines_on_two_switch_pallets(self):
        self.fill(self.p2)
        self.fill(self.p3)
        resp = self.client.put(f'/product/sos/{self.so.id}/', {'switch_group': True}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('LP3', json.dumps(resp.json()))
        self.so.refresh_from_db()
        self.assertFalse(self.so.switch_group)

    def test_turning_flag_on_allowed_when_lines_only_on_the_first(self):
        self.fill(self.p2)
        resp = self.client.put(f'/product/sos/{self.so.id}/', {'switch_group': True}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.so.refresh_from_db()
        self.assertTrue(self.so.switch_group)

    def test_anchor_change_refused_while_anchor_holds_lines(self):
        self.so.switch_group = True
        self.so.save()
        self.fill(self.p2)
        url = lambda p: f'/product/sos/{self.so.id}/pallets/{p.id}/'
        resp = self.client.put(url(self.p2), {'material_type': 'PCB1'}, format='json')
        self.assertEqual(resp.status_code, 400)
        resp = self.client.put(url(self.p1), {'material_type': 'Network Switch'}, format='json')
        self.assertEqual(resp.status_code, 400)
        resp = self.client.delete(url(self.p2))
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(Pallet.objects.filter(pk=self.p2.pk).exists())
        self.p1.refresh_from_db()
        self.p2.refresh_from_db()
        self.assertEqual((self.p1.material_type, self.p2.material_type), ('PCB1', 'Network Switch'))
        # an ordinary edit of the anchor still saves
        resp = self.client.put(url(self.p2), {'location': 'A1'}, format='json')
        self.assertEqual(resp.status_code, 200)

    def test_so_api_exposes_group(self):
        self.so.switch_group = True
        self.so.save()
        data = self.client.get(f'/product/sos/{self.so.id}/').json()
        self.assertTrue(data['switch_group'])
        self.assertEqual(data['switch_pallet_ids'], [self.p2.id, self.p3.id, self.p4.id])
        self.assertEqual(data['switch_anchor_id'], self.p2.id)

    def test_lines_on_a_member_pallet_dont_block_ordinary_pallet_edits(self):
        """The edit form always sends material_type; an unchanged one must not trip the guard."""
        self.so.switch_group = True
        self.so.save()
        self.fill(self.p3)      # e.g. added by the scanner app
        resp = self.client.put(f'/product/sos/{self.so.id}/pallets/{self.p1.id}/',
                               {'material_type': 'PCB1', 'location': 'B2'}, format='json')
        self.assertEqual(resp.status_code, 200)
