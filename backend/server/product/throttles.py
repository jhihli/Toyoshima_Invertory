from django.conf import settings
from django.utils.crypto import constant_time_compare
from rest_framework.throttling import AnonRateThrottle


class ScannerAwareAnonRateThrottle(AnonRateThrottle):
    """AnonRateThrottle, except that the warehouse scanners get their own budget.

    Scanner endpoints are anonymous (they authenticate with X-Api-Key, not a
    user), and every handheld reaches the server through the office's one public
    IP. Under the plain anon throttle they all shared a single 60/minute bucket —
    with each other and with any other anonymous caller from that office — so a
    few scanners working at once could be refused with 429.

    A request carrying the valid scanner key is counted in the 'scanner' scope
    instead: a separate bucket with its own rate. Everything else is throttled
    exactly as before. A wrong or missing key falls through to the anon bucket,
    so guessing keys buys no extra rate.
    """

    def allow_request(self, request, view):
        if self._has_scanner_key(request):
            self.scope = 'scanner'
            self.rate = self.get_rate()
            self.num_requests, self.duration = self.parse_rate(self.rate)
        return super().allow_request(request, view)

    @staticmethod
    def _has_scanner_key(request):
        key = request.META.get('HTTP_X_API_KEY', '')
        expected = getattr(settings, 'SCANNER_API_KEY', '')
        return bool(key and expected and constant_time_compare(key, expected))
