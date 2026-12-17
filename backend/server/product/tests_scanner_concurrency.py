"""多台扫描机同时操作时的并发测试。

用 TransactionTestCase + 真线程：每个线程有自己的数据库连接，和两台手持机
各发一个 HTTP 请求的情况一致。普通 TestCase 把所有操作包在一个事务里，
测不出行锁。
"""
from datetime import date
import json
import threading

from django.core.cache import cache
from django.db import connection
from django.test import Client, TransactionTestCase, override_settings

from product.models import Vendor, SO, Pallet, Box


WORKERS = 4


def run_at_once(fn, n=WORKERS):
    """n 个线程在同一时刻调用 fn(i)，返回各自的结果（按 i 排序）。"""
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        try:
            barrier.wait()
            results[i] = fn(i)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


class ScannerTestCase(TransactionTestCase):
    def setUp(self):
        # DRF 的匿名限流按 IP 记在 cache 里，测试客户端都是 127.0.0.1，
        # 不清掉的话前面测试的请求会算到这里来。
        cache.clear()


def make_pallet(so_number='SO777001', licence='lic1', gateload='1'):
    vendor, _ = Vendor.objects.get_or_create(name='TestVendor')
    so = SO.objects.create(so_number=so_number, vendor=vendor,
                           inbound_date=date(2026, 12, 2))
    return Pallet.objects.create(so=so, pallet_seq=1, licence_number=licence,
                                 gateload_number=gateload, qty=1)


@override_settings(SCANNER_API_KEY='test-key')
class AddOneBoxTests(ScannerTestCase):
    """POST scanner/pallets/<pk>/boxes/add/：服务器自己 +1，设备不再先读后写。"""

    def url(self, pallet_id):
        return f'/product/scanner/pallets/{pallet_id}/boxes/add/'

    def post(self, pallet_id, body=None, key='test-key'):
        return Client().post(self.url(pallet_id), data=json.dumps(body or {}),
                             content_type='application/json', HTTP_X_API_KEY=key)

    def test_requires_api_key(self):
        pallet = make_pallet()
        resp = Client().post(self.url(pallet.id), data='{}',
                             content_type='application/json')
        self.assertEqual(resp.status_code, 401)

    def test_adds_exactly_one_box(self):
        pallet = make_pallet()
        Box.objects.create(pallet=pallet, barcode=Box.compose_barcode(pallet))
        resp = self.post(pallet.id)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()['data']
        self.assertEqual(data['total'], 2)
        self.assertEqual(data['created']['barcode'], 'SO777001-lic1-1')
        self.assertEqual(Box.objects.filter(pallet=pallet).count(), 2)

    def test_note_is_stored(self):
        pallet = make_pallet()
        self.post(pallet.id, {'note': 'dented'})
        self.assertEqual(Box.objects.get(pallet=pallet).note, 'dented')

    def test_unknown_pallet_returns_404(self):
        resp = self.post(999999)
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.json()['success'])

    def test_simultaneous_adds_are_all_counted(self):
        """A、B、C、D 同时按「列印」：4 张标签必须对应 4 箱。"""
        pallet = make_pallet()
        results = run_at_once(lambda i: self.post(pallet.id))

        self.assertTrue(all(r.status_code == 200 for r in results))
        self.assertEqual(Box.objects.filter(pallet=pallet).count(), WORKERS)
        # 每台设备拿到的 total 各不相同——没有两台以为自己是「第 N 箱」
        totals = sorted(r.json()['data']['total'] for r in results)
        self.assertEqual(totals, list(range(1, WORKERS + 1)))


@override_settings(SCANNER_API_KEY='test-key')
class LotInboundConcurrencyTests(ScannerTestCase):
    """同一个 SO 同时建托盘：每个请求都要成功，pallet_seq 不重复。"""

    def submit(self, so_number, gate):
        return Client().post(
            '/product/scanner/',
            data=json.dumps({
                'action': 'lot_inbound',
                'so_number': so_number,
                'vendor': 'TestVendor',
                'weight_rule': 'per_pallet',
                'date': '2026-12-02',
                'licence_number': f'lic{gate}',
                'gateload_number': str(gate),
                'pallet_weight': '500',
                'pallet_qty': '1',
            }),
            content_type='application/json', HTTP_X_API_KEY='test-key',
        )

    def assert_all_saved(self, results, so_number):
        errors = [r.json() for r in results if r.status_code != 200]
        self.assertEqual(errors, [])
        seqs = sorted(Pallet.objects.filter(so__so_number=so_number)
                      .values_list('pallet_seq', flat=True))
        return seqs

    def test_existing_so_simultaneous_submits_get_distinct_seqs(self):
        make_pallet(so_number='SO777002')  # 已有 #1
        results = run_at_once(lambda i: self.submit('SO777002', gate=i + 10))
        seqs = self.assert_all_saved(results, 'SO777002')
        self.assertEqual(seqs, list(range(1, WORKERS + 2)))

    def test_brand_new_so_simultaneous_submits(self):
        """全新 SO + 全新供应商，同时送出：只建一个 SO、一个供应商，序号 1..N。"""
        results = run_at_once(lambda i: Client().post(
            '/product/scanner/',
            data=json.dumps({
                'action': 'lot_inbound', 'so_number': 'SO777003',
                'vendor': 'BrandNewVendor', 'date': '2026-12-02',
                'gateload_number': str(i), 'pallet_weight': '1',
            }),
            content_type='application/json', HTTP_X_API_KEY='test-key',
        ))
        seqs = self.assert_all_saved(results, 'SO777003')
        self.assertEqual(seqs, list(range(1, WORKERS + 1)))
        self.assertEqual(SO.objects.filter(so_number='SO777003').count(), 1)
        self.assertEqual(Vendor.objects.filter(name='BrandNewVendor').count(), 1)

    def test_different_sos_do_not_interfere(self):
        results = run_at_once(lambda i: self.submit(f'SO77710{i}', gate=1))
        self.assertTrue(all(r.status_code == 200 for r in results))
        for i in range(WORKERS):
            self.assertEqual(
                list(Pallet.objects.filter(so__so_number=f'SO77710{i}')
                     .values_list('pallet_seq', flat=True)), [1])


@override_settings(SCANNER_API_KEY='test-key')
class LotInboundWeightTests(ScannerTestCase):
    """收货时扫描机输入的是我们自己磅秤称的重量 → ACTUAL WT；IN WT GROSS 照 MSFT 单据另填。"""

    def test_scanner_weight_goes_to_actual_weight(self):
        r = Client().post('/product/scanner/', data=json.dumps({
            'action': 'lot_inbound', 'so_number': 'SO777010', 'vendor': 'TestVendor',
            'date': '2026-12-17', 'licence_number': 'lic1', 'gateload_number': '1',
            'pallet_weight': '647', 'pallet_qty': '1',
        }), content_type='application/json', HTTP_X_API_KEY='test-key')
        self.assertEqual(r.status_code, 200)
        p = Pallet.objects.get(so__so_number='SO777010')
        self.assertEqual(p.actual_weight, 647)
        self.assertEqual(p.in_weight_gross, 0)

    def test_total_weight_falls_back_to_actual_until_gross_is_filled(self):
        p1 = make_pallet(so_number='SO777011')
        p1.actual_weight = 600
        p1.save()
        Pallet.objects.create(so=p1.so, pallet_seq=2, qty=1, in_weight_gross=700, actual_weight=690)
        self.assertEqual(p1.so.total_pallet_weight, 1300)
