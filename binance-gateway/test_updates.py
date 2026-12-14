import json
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch
from urllib.request import urlopen

from binance_client import BinanceError, epoch_ms
from cache import Cache, DAY_MS, order_row
from gateway import Gateway, Handler
from history import WINDOW_MS, history_start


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

    def start_history_worker(self):
        worker = threading.Thread(target=self.gateway.history.run, daemon=True)
        worker.start()
        self.gateway.threads.append(worker)

    def wait_for_orders(self, symbol, period='7day', expected_state='ready'):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            _, result = self.gateway.read_history('orders', symbol, period)
            if result['history']['state'] not in ('queued', 'loading'):
                self.assertEqual(result['history']['state'], expected_state, result['history'])
                return result
            time.sleep(0.01)
        self.fail('委托历史补查未完成')

    def test_reconnect_refreshes_cached_order_status_through_http(self):
        symbol = 'BTCUSDT'
        start = history_start(self.stamp, 7)
        cached = order_row('ordinary', {
            'symbol': symbol, 'orderId': 42, 'time': start + DAY_MS,
            'status': 'NEW', 'updateTime': start + DAY_MS,
        })
        cached_conditional = order_row('conditional', {
            'symbol': symbol, 'algoId': 84, 'createTime': start + 2 * DAY_MS,
            'algoStatus': 'NEW', 'updateTime': start + 2 * DAY_MS,
        })
        self.gateway.cache.save_history('ordinary', symbol, [cached], start, self.stamp, covered=True)
        self.gateway.cache.save_history('conditional', symbol, [cached_conditional], start, self.stamp, covered=True)

        def fetch(endpoint, **params):
            if endpoint == '/fapi/v1/allOrders':
                return [{
                    'symbol': symbol, 'orderId': 42, 'time': cached['time'],
                    'status': 'FILLED', 'updateTime': self.stamp,
                }]
            if endpoint == '/fapi/v1/allAlgoOrders':
                return [{
                    'symbol': symbol, 'algoId': 84, 'createTime': cached_conditional['time'],
                    'algoStatus': 'FINISHED', 'updateTime': self.stamp,
                }]
            return []

        self.client.get.return_value = []
        self.start_history_worker()
        initial = self.wait_for_orders(symbol)
        self.assertEqual([row['status'] for row in initial['data']], ['NEW', 'NEW'])
        self.client.get.reset_mock()
        self.client.get.side_effect = fetch
        self.gateway.history.stream_changed(False)
        self.gateway.history.stream_changed(True)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.gateway = self.gateway
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server_thread.join)
        self.addCleanup(server.shutdown)

        url = f'http://127.0.0.1:{server.server_port}/v1/orders?symbol={symbol}&period=7day'
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            with urlopen(url, timeout=1) as response:
                result = json.load(response)
            if result['history']['state'] == 'ready':
                break
            time.sleep(0.01)

        self.assertEqual(result['history']['state'], 'ready')
        self.assertEqual({row['kind']: row['status'] for row in result['data']}, {
            'ordinary': 'FILLED', 'conditional': 'FINISHED',
        })
        calls = self.client.get.call_args_list
        self.assertCountEqual([call.args[0] for call in calls], ['/fapi/v1/allOrders', '/fapi/v1/allAlgoOrders'])
        self.assertTrue(all(call.kwargs['endTime'] - call.kwargs['startTime'] + 1 <= WINDOW_MS for call in calls))

    def test_force_history_refresh_rechecks_open_orders_in_covered_windows(self):
        symbol = 'BTCUSDT'
        start = history_start(self.stamp, 7)
        cached = order_row('ordinary', {
            'symbol': symbol, 'orderId': 43, 'time': start + DAY_MS,
            'status': 'PARTIALLY_FILLED', 'updateTime': start + DAY_MS,
        })
        self.gateway.cache.save_history('ordinary', symbol, [cached], start, self.stamp, covered=True)
        self.gateway.cache.save_history('conditional', symbol, [], start, self.stamp, covered=True)
        self.client.get.return_value = []
        self.start_history_worker()
        self.assertEqual(self.wait_for_orders(symbol)['data'][0]['status'], 'PARTIALLY_FILLED')
        self.client.get.reset_mock()
        self.client.get.side_effect = lambda endpoint, **params: [{
            'symbol': symbol, 'orderId': 43, 'time': cached['time'],
            'status': 'FILLED', 'updateTime': self.stamp,
        }] if endpoint == '/fapi/v1/allOrders' else []

        self.gateway.read_history('orders', symbol, '7day', force=True)
        result = self.wait_for_orders(symbol)
        self.assertEqual(result['data'][0]['status'], 'FILLED')
        self.assertEqual(self.client.get.call_count, 1)
        call = self.client.get.call_args
        self.assertEqual(call.args, ('/fapi/v1/allOrders',))
        params = call.kwargs
        self.assertLessEqual(params['endTime'] - params['startTime'] + 1, WINDOW_MS)

    def test_first_request_and_longer_history_after_stream_connect_refresh_cached_orders(self):
        symbol = 'BTCUSDT'
        start = history_start(self.stamp, 90)
        orders = [{'symbol': symbol, 'orderId': days, 'time': self.stamp - days * DAY_MS, 'status': 'NEW'}
                  for days in (1, 45)]
        cached = [order_row('ordinary', order) for order in orders]
        self.gateway.cache.save_history('ordinary', symbol, cached, start, self.stamp, covered=True)
        self.gateway.cache.save_history('conditional', symbol, [], start, self.stamp, covered=True)

        def fetch(endpoint, **params):
            return [{**order, 'status': 'FILLED', 'updateTime': self.stamp} for order in orders
                    if params['startTime'] <= order['time'] <= params['endTime']]

        self.gateway.history.stream_changed(True)
        self.client.get.side_effect = fetch
        self.start_history_worker()
        result = self.wait_for_orders(symbol)
        self.assertEqual([row['status'] for row in result['data']], ['FILLED'])
        self.client.get.assert_called_once()
        result = self.wait_for_orders(symbol, '3month')
        self.assertEqual([row['status'] for row in result['data']], ['FILLED', 'FILLED'])
        self.assertEqual(self.client.get.call_count, 2)

    @patch('history.time')
    def test_failed_order_refresh_is_retried_after_backoff(self, clock):
        symbol = 'BTCUSDT'
        start = history_start(self.stamp, 7)
        order = {'symbol': symbol, 'orderId': 45, 'time': start + DAY_MS, 'status': 'NEW'}
        self.gateway.cache.save_history('ordinary', symbol, [order_row('ordinary', order)], start, self.stamp, covered=True)
        self.gateway.cache.save_history('conditional', symbol, [], start, self.stamp, covered=True)
        self.client.get.side_effect = [BinanceError('temporary', retry_after=30), [
            {**order, 'status': 'FILLED', 'updateTime': self.stamp},
        ]]

        clock.monotonic.return_value = 100
        self.gateway.read_history('orders', symbol, '7day', force=True)
        self.start_history_worker()
        self.wait_for_orders(symbol, expected_state='error')
        clock.monotonic.return_value = 129
        self.wait_for_orders(symbol, expected_state='error')
        self.client.get.assert_called_once()
        clock.monotonic.return_value = 130
        result = self.wait_for_orders(symbol)
        self.assertEqual(result['data'][0]['status'], 'FILLED')
        self.assertEqual(self.client.get.call_count, 2)

    def test_refresh_combines_recent_gap_and_open_orders_without_rescanning_closed_orders(self):
        symbol = 'BTCUSDT'
        start = history_start(self.stamp, 90)
        recent = self.stamp - DAY_MS
        rows = [order_row('ordinary', {
            'symbol': symbol, 'orderId': ident, 'time': stamp, 'status': status,
        }) for ident, stamp, status in [(1, start, 'FILLED'), (2, recent, 'NEW'), (3, recent + 1, 'PARTIALLY_FILLED')]]
        self.gateway.cache.save_history('ordinary', symbol, rows, start, self.stamp - 1000, covered=True)
        self.gateway.cache.save_history('conditional', symbol, [], start, self.stamp, covered=True)
        self.client.get.return_value = []

        self.gateway.read_history('orders', symbol, '3month', force=True)
        self.start_history_worker()
        self.wait_for_orders(symbol, '3month')

        self.client.get.assert_called_once()
        call = self.client.get.call_args
        self.assertEqual(call.args, ('/fapi/v1/allOrders',))
        self.assertLessEqual(call.kwargs['startTime'], recent)
        self.assertEqual(call.kwargs['endTime'], self.stamp)
        self.assertLessEqual(self.stamp - call.kwargs['startTime'] + 1, WINDOW_MS)
