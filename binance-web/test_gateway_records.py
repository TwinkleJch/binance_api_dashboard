import unittest
from unittest.mock import patch

from binance_um_live import GatewayRecords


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
