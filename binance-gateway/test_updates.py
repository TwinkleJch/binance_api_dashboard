import unittest
from unittest.mock import Mock

from binance_client import BinanceError, epoch_ms
from cache import Cache, order_row
from gateway import Gateway


class GatewayUpdatesTest(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.stamp = epoch_ms()
        self.client.exchange_ms.return_value = self.stamp
        self.gateway = Gateway(self.client, Cache(':memory:'))
        self.addCleanup(self.gateway.close)

    def test_fill_updates_orders_and_trades_without_waiting_for_rest(self):
        cache = self.gateway.cache
        symbol = 'BTCUSDC'
        order = order_row('ordinary', {'symbol': symbol, 'orderId': 42, 'time': self.stamp - 1, 'status': 'NEW'})
        cache.begin_order_sync()
        cache.finish_order_sync([order], self.stamp - 1)
        cursor = self.gateway.updates.read('')['cursor']
        event = {'e': 'ORDER_TRADE_UPDATE', 'T': self.stamp, 'o': {
            's': symbol, 'i': 42, 'X': 'FILLED', 'x': 'TRADE', 'S': 'BUY',
            't': 77, 'l': '0.01', 'L': '60000', 'T': self.stamp,
        }}

        self.gateway._handle_event(event, event['e'])
        _, update = self.gateway.read_updates(cursor)
        self.assertCountEqual(update['changed'], ['account', 'orders', 'trades'])
        _, orders = self.gateway.read_open_orders(None)
        _, trades = self.gateway.read_history('trades', None, '3month')
        self.assertEqual(orders['data'], [])
        self.assertEqual([(trade['symbol'], trade['id']) for trade in trades['data']], [(symbol, '77')])
        self.assertTrue(self.gateway.wake_account.is_set())
        self.client.get.assert_not_called()

    def test_price_estimation_waits_for_coherent_account_after_event(self):
        account = {'totalMarginBalance': '100', 'totalMaintMargin': '2', 'totalUnrealizedProfit': '0',
                   'positions': [{'symbol': 'BTCUSDC', 'positionSide': 'BOTH', 'positionAmt': '0.01'}], 'assets': []}
        positions = [{**account['positions'][0], 'marginAsset': 'USDC'}]
        routes = {'/fapi/v3/positionRisk': positions, '/fapi/v3/account': account}
        self.client.get.side_effect = lambda endpoint: routes[endpoint]
        gateway = self.gateway
        cache = gateway.cache
        cache.save_snapshot('margin-settings', self.stamp, {'multiAssets': True, 'marginTypes': {'BTCUSDC': 'CROSSED'}})
        cache.save_snapshot('risk-tiers', self.stamp, {'BTCUSDC': [{'notionalFloor': 0}]})
        cache.save_snapshot('asset-index', self.stamp, {'USDCUSD': {'bidRate': '1', 'askRate': '1'}})
        gateway.config_calibrated = gateway.config_revision
        gateway.stream.update(state='connected')
        gateway._refresh_account()
        self.assertTrue(gateway.read_live()[1]['marketReady'])

        cursor = gateway.updates.read('')['cursor']
        gateway._handle_event({}, 'ACCOUNT_UPDATE')
        _, changed = gateway.read_updates(cursor)
        self.assertTrue(changed['live']['data']['reconciling'])
        self.assertFalse(changed['live']['data']['marketReady'])
        calibrated = cache.snapshot('account')

        routes['/fapi/v3/positionRisk'] = []
        with self.assertRaises(BinanceError):
            gateway._refresh_account()
        self.assertEqual(cache.snapshot('account'), calibrated)
        routes['/fapi/v3/positionRisk'] = positions
        gateway._refresh_account()
        self.assertTrue(gateway.read_live()[1]['marketReady'])

        cache.save_snapshot('asset-index', self.stamp - 120_000, {'USDCUSD': {'bidRate': '1', 'askRate': '1'}})
        _, sample = gateway.read_live()
        self.assertFalse(sample['marketReady'])
        self.assertFalse(sample['stale'])
        self.assertTrue(sample['reference']['status']['rates']['stale'])
        self.assertFalse(sample['reference']['status']['tiers']['stale'])

    def test_updates_resume_after_gateway_restart(self):
        updates = self.gateway.updates
        initial = updates.read('')
        updates.publish('market')
        updates.publish('trades', 'orders')
        current = updates.read(initial['cursor'])
        self.assertCountEqual(current['changed'], ['market', 'trades', 'orders'])
        self.assertEqual(updates.read(current['cursor'], timeout=0)['changed'], [])
        restarted = Gateway(self.client, Cache(':memory:'))
        self.addCleanup(restarted.close)
        self.assertCountEqual(
            restarted.updates.read(current['cursor'])['changed'],
            ['account', 'market', 'orders', 'settings', 'trades'],
        )
