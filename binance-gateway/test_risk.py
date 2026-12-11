import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from risk import (
    RiskSettingsStore,
    UnsupportedMarginMode,
    build_current_scenario_snapshot,
    build_scenario_snapshot,
    calculate_price_path,
    calculate_live_risk,
    calculate_scenario,
    validate_risk_settings,
)


def live_sample(*, multi_assets=True, margin_type='CROSSED'):
    return {
        'asOf': 1_800_000_000_000,
        'stale': False,
        'reconciling': False,
        'privateConnected': True,
        'multiAssets': multi_assets,
        'marginTypes': {'BTCUSDT': margin_type},
        'marketReady': True,
        'account': {
            'totalMarginBalance': '10000',
            'totalMaintMargin': '20',
            'totalUnrealizedProfit': '500',
            'positions': [{
                'symbol': 'BTCUSDT',
                'positionSide': 'BOTH',
                'positionAmt': '0.1',
                'notional': '5000',
                'unrealizedProfit': '500',
                'maintMargin': '20',
            }],
            'assets': [{'asset': 'USDT', 'marginBalance': '10000'}],
        },
        'positions': [{
            'symbol': 'BTCUSDT',
            'positionSide': 'BOTH',
            'positionAmt': '0.1',
            'marginAsset': 'USDT',
            'entryPrice': '45000',
        }],
        'reference': {
            'tiers': {
                'BTCUSDT': [
                    {
                        'notionalFloor': '0',
                        'notionalCap': '10000',
                        'maintMarginRatio': '0.004',
                        'cum': '0',
                    },
                    {
                        'notionalFloor': '10000',
                        'notionalCap': '50000',
                        'maintMarginRatio': '0.005',
                        'cum': '10',
                    },
                ],
            },
            'rates': {
                'USDTUSD': {'bidRate': '1', 'askRate': '1'},
            },
            'status': {
                'tiers': {'stale': False},
                'rates': {'stale': False},
            },
        },
    }


class RiskSettingsTest(unittest.TestCase):
    def test_settings_require_cents_and_a_lower_funding_line(self):
        self.assertEqual(
            validate_risk_settings({'initialBuffer': '10000.00', 'fundingBuffer': '2500.50'}),
            {'initialBuffer': '10000.00', 'fundingBuffer': '2500.50'},
        )
        with self.assertRaisesRegex(ValueError, '两位小数'):
            validate_risk_settings({'fundingBuffer': '2500.501'})
        with self.assertRaisesRegex(ValueError, '低于'):
            validate_risk_settings({'initialBuffer': '2500', 'fundingBuffer': '2500'})

    def test_corrupt_non_object_settings_file_is_reported_and_can_be_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'risk-settings.json'
            path.write_text(json.dumps([]), encoding='utf-8')
            store = RiskSettingsStore(path)

            self.assertIsNotNone(store.read()['error'])
            saved = store.update({'initialBuffer': '10000.00', 'fundingBuffer': None}, 123)

            self.assertEqual(saved['initialBuffer'], '10000.00')
            self.assertTrue(saved['saved'])
            self.assertIsNone(saved['error'])
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['updatedAt'], 123)

    def test_legacy_migration_preserves_existing_gateway_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RiskSettingsStore(Path(directory) / 'risk-settings.json')
            store.update({'initialBuffer': '10000.00', 'fundingBuffer': '2500.00'}, 123)
            saved = store.update(
                {'initialBuffer': '5000.00', 'fundingBuffer': '1000.00'},
                456,
                if_unsaved=True,
            )

        self.assertEqual(saved['initialBuffer'], '10000.00')
        self.assertEqual(saved['fundingBuffer'], '2500.00')
        self.assertEqual(saved['updatedAt'], 123)


class ScenarioCalculationTest(unittest.TestCase):
    def setUp(self):
        self.snapshot = build_scenario_snapshot(
            live_sample(),
            {'initialBuffer': '10000.00', 'fundingBuffer': '9600.00'},
        )

    def test_simulated_addition_reports_quantity_cost_and_account_buffer(self):
        result = calculate_scenario(self.snapshot, {
            'prices': {'BTCUSDT': '40000'},
            'additions': [{'symbol': 'BTCUSDT', 'price': '45000', 'quantity': '0.01'}],
        })

        position = result['positions'][0]['simulated']
        self.assertEqual(position['qty'], '0.11')
        self.assertEqual(position['averageEntry'], '45000')
        self.assertEqual(position['pnl'], '-550')
        self.assertEqual(result['account']['equity'], '8950')
        self.assertEqual(result['account']['maintenanceMargin'], '17.6')
        self.assertEqual(result['account']['remainingBuffer'], '8932.4')
        self.assertTrue(result['account']['atFundingLine'])

    def test_price_path_carries_forward_each_addition(self):
        result = calculate_price_path(self.snapshot, {
            'steps': [
                {
                    'label': 'first level',
                    'prices': {'BTCUSDT': '40000'},
                    'additions': [{'symbol': 'BTCUSDT', 'price': '40000', 'quantity': '0.01'}],
                },
                {
                    'label': 'second level',
                    'prices': {'BTCUSDT': '30000'},
                    'additions': [{'symbol': 'BTCUSDT', 'price': '30000', 'quantity': '0.01'}],
                },
            ],
        })

        self.assertEqual(result['firstFundingLineStep'], 1)
        self.assertEqual(result['firstLiquidationStep'], None)
        self.assertEqual(result['steps'][1]['positions'][0]['simulated']['qty'], '0.12')
        self.assertEqual(result['steps'][1]['account']['remainingBuffer'], '7885.6')

    def test_price_path_checks_risk_before_a_step_fill(self):
        snapshot = build_scenario_snapshot(live_sample(), {
            'initialBuffer': None, 'fundingBuffer': '9300.00',
        })
        result = calculate_price_path(snapshot, {'steps': [
            {'prices': {'BTCUSDT': '40000'}, 'additions': [
                {'symbol': 'BTCUSDT', 'price': '500', 'quantity': '0.01'},
            ]},
        ]})
        self.assertEqual(result['firstFundingLineStep'], 1)
        self.assertEqual(result['firstFundingLinePhase'], 'beforeAdditions')
        self.assertEqual(result['steps'][0]['beforeAdditions']['remainingBuffer'], '8984')
        self.assertEqual(result['steps'][0]['account']['remainingBuffer'], '9377.4')

    def test_price_path_checks_the_current_account_before_any_step(self):
        result = calculate_price_path(self.snapshot, {'steps': [{'prices': {'BTCUSDT': '60000'}}]})
        self.assertEqual(result['lineStatus']['funding'], 'not-reached')
        snapshot = {**self.snapshot, 'account': {**self.snapshot['account'], 'equity': '10'}}
        result = calculate_price_path(snapshot, {'steps': [{'prices': {'BTCUSDT': '60000'}}]})
        self.assertEqual(result['firstLiquidationStep'], 0)
        self.assertEqual(result['firstLiquidationPhase'], 'start')

    def test_simulated_addition_uses_fill_price_as_mark_by_default(self):
        result = calculate_scenario(self.snapshot, {
            'additions': [{'symbol': 'BTCUSDT', 'price': '40000', 'quantity': '0.01'}],
        })
        self.assertEqual(result['positions'][0]['simulated']['mark'], '40000')
        self.assertEqual(result['account']['equity'], '9000')

    def test_scenario_rejects_accounts_outside_supported_margin_modes(self):
        with self.assertRaises(UnsupportedMarginMode):
            build_scenario_snapshot(
                live_sample(multi_assets=False),
                {'initialBuffer': None, 'fundingBuffer': None},
            )
        with self.assertRaises(UnsupportedMarginMode):
            build_scenario_snapshot(
                live_sample(margin_type='ISOLATED'),
                {'initialBuffer': None, 'fundingBuffer': None},
            )

    def test_decimal_outputs_remain_finite_and_exact(self):
        result = calculate_scenario(self.snapshot, {'prices': {'BTCUSDT': '40000.01'}})
        self.assertEqual(
            Decimal(result['account']['remainingBuffer']),
            Decimal('8984.000996'),
        )

    def test_scenario_and_path_report_the_same_valuation_basis(self):
        live = live_sample()
        snapshot = build_current_scenario_snapshot(
            live,
            {'initialBuffer': '10000.00', 'fundingBuffer': '2500.00'},
            {'BTCUSDT': {'price': '51000', 'asOf': live['asOf'] + 1000}},
            live['asOf'] + 2000,
        )
        scenario = calculate_scenario(snapshot, {'prices': {'BTCUSDT': '50000'}})
        path = calculate_price_path(snapshot, {
            'steps': [{'prices': {'BTCUSDT': '50000'}}],
        })

        self.assertEqual(snapshot['valuationBasis'], 'mark-price')
        for result in (scenario, path):
            self.assertEqual(result['snapshotAsOf'], live['asOf'])
            self.assertEqual(result['marketAsOf'], live['asOf'] + 1000)
            self.assertEqual(result['marketPrices'], {'BTCUSDT': '51000'})
            self.assertEqual(result['valuationBasis'], 'mark-price')

    def test_incomplete_path_reports_line_status_as_unknown(self):
        scenario = calculate_scenario(self.snapshot, {'prices': {'BTCUSDT': '600000'}})
        path = calculate_price_path(self.snapshot, {
            'steps': [{'prices': {'BTCUSDT': '600000'}}],
        })

        self.assertFalse(scenario['complete'])
        self.assertIsNone(scenario['account']['atFundingLine'])
        self.assertIsNone(scenario['account']['liquidationLineReached'])
        self.assertFalse(path['complete'])
        self.assertEqual(path['lineStatus']['funding'], 'unknown')
        self.assertEqual(path['lineStatus']['liquidation'], 'unknown')

    def test_live_risk_uses_fresh_mark_price_and_reports_both_sample_times(self):
        live = live_sample()
        quotes = {'BTCUSDT': {'price': '51000', 'asOf': live['asOf'] + 1000}}

        result = calculate_live_risk(
            live,
            {'initialBuffer': '10000.00', 'fundingBuffer': '2500.00'},
            quotes,
            live['asOf'] + 2000,
        )

        self.assertTrue(result['available'])
        self.assertEqual(result['accountAsOf'], live['asOf'])
        self.assertEqual(result['marketAsOf'], live['asOf'] + 1000)
        self.assertEqual(result['account']['equity'], '10100')
        self.assertEqual(result['account']['maintenanceMargin'], '20.4')
        self.assertEqual(result['account']['remainingBuffer'], '10079.6')
        self.assertEqual(result['positions'][0]['simulated']['mark'], '51000')
        self.assertEqual(result['positions'][0]['simulated']['pnl'], '600')

    def test_current_scenario_snapshot_is_rebased_to_fresh_mark_price(self):
        live = live_sample()
        snapshot = build_current_scenario_snapshot(
            live,
            {'initialBuffer': None, 'fundingBuffer': None},
            {'BTCUSDT': {'price': '51000', 'asOf': live['asOf'] + 1000}},
            live['asOf'] + 2000,
        )

        self.assertEqual(snapshot['asOf'], live['asOf'])
        self.assertEqual(snapshot['marketAsOf'], live['asOf'] + 1000)
        self.assertEqual(snapshot['positions'][0]['mark'], '51000')
        self.assertEqual(snapshot['positions'][0]['pnl'], '600')
        self.assertEqual(snapshot['positions'][0]['mm'], '20.4')
        self.assertEqual(snapshot['account']['equity'], '10100')
        self.assertEqual(snapshot['account']['mm'], '20.4')

    def test_live_risk_falls_back_to_account_snapshot_when_quotes_are_unusable(self):
        live = live_sample()
        settings = {'initialBuffer': None, 'fundingBuffer': None}
        cases = (
            ({}, live['asOf'] + 2000),
            ({'BTCUSDT': {'price': '51000', 'asOf': live['asOf'] + 1000}}, live['asOf'] + 7000),
            ({'BTCUSDT': {'price': '51000', 'asOf': live['asOf'] - 1}}, live['asOf'] + 1000),
            ({'BTCUSDT': {'price': '51000', 'asOf': live['asOf'] + 3000}}, live['asOf'] + 1000),
        )

        for quotes, now_ms in cases:
            with self.subTest(quotes=quotes, now_ms=now_ms):
                result = calculate_live_risk(live, settings, quotes, now_ms)
                self.assertTrue(result['available'])
                self.assertEqual(result['valuationBasis'], 'account-snapshot')
                self.assertIsNone(result['marketAsOf'])
                self.assertEqual(result['account']['equity'], '10000')
                self.assertEqual(result['positions'][0]['simulated']['mark'], '50000')
                self.assertTrue(result['marketError'])
