import threading
import time
import unittest
from unittest.mock import Mock

from cache import Cache, DAY_MS, trade_row
from gateway import Gateway
from history import LIMIT, TRADE_SETTLE_MS, WINDOW_MS, history_start


class TradeHistoryTest(unittest.TestCase):
    def test_all_symbols_discovery_uses_cached_trades_and_requests_only_each_symbol(self):
        end = 1_800_000_000_000
        start = history_start(end, 90)
        settled_end = end - TRADE_SETTLE_MS
        trades = [
            {'symbol': 'BTCUSDC', 'id': 1, 'orderId': 10, 'time': end - DAY_MS},
            {'symbol': 'ETHUSDC', 'id': 2, 'orderId': 20, 'time': end - 60 * DAY_MS},
        ]
        client = Mock()
        client.exchange_ms.return_value = end
        requests = []

        def get(endpoint, *, startTime, endTime, limit, symbol=None):
            requests.append((endpoint, startTime, endTime, symbol))
            if endpoint == '/fapi/v1/income':
                income = [
                    {'symbol': row['symbol'], 'tranId': row['id'], 'time': row['time']}
                    for row in trades
                ]
                return [row for row in income if startTime <= row['time'] <= endTime]
            self.assertEqual(endpoint, '/fapi/v1/userTrades')
            self.assertIsNotNone(symbol)
            return [row for row in trades if row['symbol'] == symbol
                    and startTime <= row['time'] <= endTime]

        client.get.side_effect = get
        cache = Cache(':memory:')
        gateway = Gateway(client, cache)
        self.addCleanup(gateway.close)
        cache.save_history('trade', 'BTCUSDC', [trade_row(trades[0])], start, settled_end, covered=True)

        _, initial = gateway.read_history('trades', None, '3month')
        self.assertEqual(initial['history']['state'], 'queued')
        self.assertEqual(initial['symbols'], [{'symbol': 'BTCUSDC', 'count': 1}])

        worker = threading.Thread(target=gateway.history.run, daemon=True)
        worker.start()
        gateway.threads.append(worker)

        def read_completed(symbol):
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                _, result = gateway.read_history('trades', symbol, '3month')
                if result['history']['state'] not in ('queued', 'loading'):
                    self.assertEqual(result['history']['state'], 'ready', result['history'])
                    return result
                time.sleep(0.01)
            self.fail('成交历史补查未完成')

        result = read_completed(None)
        self.assertEqual(result['symbols'], [
            {'symbol': 'BTCUSDC', 'count': 1}, {'symbol': 'ETHUSDC', 'count': 1},
        ])
        self.assertEqual(result['history']['coveredRanges'], {'trade': [(start, settled_end)]})
        self.assertEqual(len(result['data']), 2)
        self.assertEqual(sum(endpoint == '/fapi/v1/income' for endpoint, *_ in requests), 13)
        trade_requests = [request for request in requests if request[0] == '/fapi/v1/userTrades']
        self.assertEqual(len(trade_requests), 13)
        self.assertTrue(all(request[3] == 'ETHUSDC' for request in trade_requests))
        for _, first, last, _ in trade_requests:
            self.assertLessEqual(last - first + 1, WINDOW_MS)

        before_refresh = len(requests)
        selected = read_completed('ETHUSDC')
        self.assertEqual([row['symbol'] for row in selected['data']], ['ETHUSDC'])
        self.assertEqual(len(requests), before_refresh)

    def test_income_history_splits_full_time_windows_without_page_parameter(self):
        cache = Cache(':memory:')
        client = Mock()
        calls = []

        def get(endpoint, **params):
            calls.append((endpoint, params))
            self.assertEqual(endpoint, '/fapi/v1/income')
            self.assertNotIn('page', params)
            self.assertEqual(params['limit'], LIMIT)
            if params['startTime'] == 100 and params['endTime'] == 200:
                return [{'symbol': 'BTCUSDC', 'time': 100, 'tranId': str(index)}
                        for index in range(LIMIT)]
            return []

        client.get.side_effect = get
        gateway = Gateway(client, cache)
        self.addCleanup(gateway.close)

        self.assertTrue(gateway.history._window('trade-symbols', None, 100, 200))
        self.assertEqual(len(calls), 3)
        self.assertEqual(cache.ranges('trade-symbols', None, 100, 200), [(100, 200)])
        self.assertEqual(cache.snapshot('trade-symbols')['data']['BTCUSDC'], 100)

    def test_refresh_reads_only_uncovered_time_after_cached_ranges(self):
        end = 1_800_000_000_000
        start = history_start(end, 90)
        old_end = end - TRADE_SETTLE_MS
        cache = Cache(':memory:')
        rows = [
            {'symbol': 'BTCUSDC', 'id': 1, 'orderId': 10, 'time': end - DAY_MS},
            {'symbol': 'ETHUSDC', 'id': 2, 'orderId': 20, 'time': end - 60 * DAY_MS},
        ]
        client = Mock()
        client.exchange_ms.return_value = end
        cache.save_history('trade', 'BTCUSDC', [trade_row(rows[0])], start, old_end, covered=True)
        cache.save_history('trade', 'ETHUSDC', [trade_row(rows[1])], start, old_end, covered=True)
        cache.save_snapshot('trade-symbols', end, {
            'BTCUSDC': end - DAY_MS, 'ETHUSDC': end - 60 * DAY_MS,
        })
        gateway = Gateway(client, cache)
        self.addCleanup(gateway.close)

        new_end = end + 60_000
        client.exchange_ms.return_value = new_end
        client.get.side_effect = lambda endpoint, **params: []
        _, result = gateway.read_history('trades', 'ETHUSDC', '3month', force=True)
        self.assertEqual(result['history']['state'], 'queued')

        worker = threading.Thread(target=gateway.history.run, daemon=True)
        worker.start()
        gateway.threads.append(worker)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            job = gateway.history.jobs.get(('trades', 'ETHUSDC'), {})
            if job.get('state') == 'ready':
                break
            time.sleep(0.01)
        trade_calls = [call for call in client.get.call_args_list
                       if call.args == ('/fapi/v1/userTrades',)]
        self.assertEqual(len(trade_calls), 1)
        params = trade_calls[0].kwargs
        self.assertEqual(params['symbol'], 'ETHUSDC')
        self.assertEqual(params['startTime'], old_end + 1)
        self.assertEqual(params['endTime'], new_end - TRADE_SETTLE_MS)
        self.assertEqual(params['limit'], LIMIT)

    def test_shared_ranges_reports_only_time_covered_for_every_symbol(self):
        cache = Cache(':memory:')
        cache.save_history('trade', 'BTCUSDC', [], 100, 300, covered=True)
        cache.save_history('trade', 'ETHUSDC', [], 200, 400, covered=True)
        cache.save_history('trade', 'ETHUSDC', [], 500, 600, covered=True)
        cache.save_history('trade', None, [], 100, 700, covered=True)
        self.assertEqual(cache.ranges('trade', 'BTCUSDC', 0, 700), [(100, 300)])
        self.assertEqual(cache.shared_ranges('trade', ['BTCUSDC', 'ETHUSDC'], 0, 700), [(200, 300)])
        cache.close()
