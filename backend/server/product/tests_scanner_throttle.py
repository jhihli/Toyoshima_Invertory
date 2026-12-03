"""扫描机专用限流桶。

所有手持机经同一个公网 IP 访问，旧的 anon 限流让它们共用 60 次/分钟。
带正确 X-Api-Key 的请求现在计入独立的 'scanner' 桶。
"""
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings

from product.throttles import ScannerAwareAnonRateThrottle

URL = '/product/scanner/pallets/lookup/'
SMALL_RATES = {'anon': '2/minute', 'user': '600/minute', 'scanner': '4/minute'}


@override_settings(SCANNER_API_KEY='test-key')
@patch.object(ScannerAwareAnonRateThrottle, 'THROTTLE_RATES', SMALL_RATES)
class ScannerThrottleTests(TestCase):
    def setUp(self):
        cache.clear()

    def scanner(self):
        # 空 barcode → 404；关心的只是有没有被 429 挡住。
        return self.client.get(URL, HTTP_X_API_KEY='test-key').status_code

    def anon(self, key=None):
        extra = {'HTTP_X_API_KEY': key} if key else {}
        return self.client.get(URL, **extra).status_code

    def test_scanner_gets_its_own_larger_budget(self):
        codes = [self.scanner() for _ in range(4)]
        self.assertNotIn(429, codes, 'more than the anon rate must pass')
        self.assertEqual(self.scanner(), 429)

    def test_scanner_traffic_does_not_use_up_the_anon_bucket(self):
        for _ in range(4):
            self.scanner()
        self.assertEqual(self.anon(), 401)   # throttle let it through

    def test_anon_traffic_does_not_use_up_the_scanner_bucket(self):
        for _ in range(2):
            self.anon()
        self.assertEqual(self.anon(), 429)
        self.assertNotEqual(self.scanner(), 429)

    def test_wrong_key_counts_as_anon(self):
        codes = [self.anon(key='guess') for _ in range(3)]
        self.assertEqual(codes, [401, 401, 429])


class ScannerRateConfiguredTests(TestCase):
    def test_settings_define_a_scanner_rate(self):
        rates = settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']
        self.assertIn('scanner', rates)
        self.assertIn(
            'product.throttles.ScannerAwareAnonRateThrottle',
            settings.REST_FRAMEWORK['DEFAULT_THROTTLE_CLASSES'],
        )
