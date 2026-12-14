import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.request import urlopen

from binance_um_live import DashboardHandler, GatewayRecords


class GatewayRecordsCompatibilityTest(unittest.TestCase):
    def setUp(self):
        self.gateway = GatewayRecords()

    def test_missing_review_and_symbols_routes_use_legacy_readers(self):
        with patch.object(self.gateway, '_get', return_value=(404, {'error': 'missing'})):
            self.assertIsNone(self.gateway.read_symbols())
            self.assertIsNone(self.gateway.read_review('BTCUSDT', '3month'))

    def test_old_gateway_scenario_reuses_the_live_snapshot(self):
        old_live = {
            'asOf': 1800000000000,
            'account': {'totalMarginBalance': '2600', 'totalMaintMargin': '0',
                        'totalUnrealizedProfit': '0', 'assets': [], 'positions': []},
            'positions': [], 'multiAssets': True, 'marginTypes': {},
            'reference': {'tiers': {}, 'rates': {}, 'status': {}},
            'marketReady': True, 'marketUntil': 1800000025000,
            'stale': False, 'error': None, 'reconciling': False, 'privateConnected': True,
        }
        with patch.object(self.gateway, '_get', side_effect=[(404, {}), (200, old_live)]) as get:
            status, scenario = self.gateway.read_live(scenario=True)

        self.assertEqual(status, 200)
        self.assertEqual(scenario['account']['equity'], '2600')
        self.assertFalse(scenario['stale'])
        self.assertEqual([call.args[0] for call in get.call_args_list], ['/v1/scenario', '/v1/live'])

    def test_unavailable_supported_gateway_keeps_its_error(self):
        result = (503, {'error': 'reconciling'})
        with patch.object(self.gateway, '_get', return_value=result):
            self.assertEqual(self.gateway.read_live(scenario=True), result)
            self.assertEqual(self.gateway.read_symbols(), result)
            self.assertEqual(self.gateway.read_review('BTCUSDT', '3month'), result)


class DashboardAssetTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), DashboardHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)

    def test_risk_format_script_is_served_for_the_dashboard_page(self):
        base = f'http://127.0.0.1:{self.server.server_port}'
        with urlopen(base + '/scenario') as page:
            html = page.read().decode('utf-8')
            self.assertIn('src="risk-format.js"', html)
            self.assertIn("script-src 'self'", page.headers['Content-Security-Policy'])

        with urlopen(base + '/risk-format.js') as script:
            source = script.read().decode('utf-8')
            self.assertEqual(script.headers['Content-Type'], 'text/javascript; charset=utf-8')
            self.assertIn('formatMarginRatio', source)
