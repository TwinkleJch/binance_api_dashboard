import threading
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from cache import Cache, DAY_MS, trade_row
from gateway import Gateway
from history import LIMIT, TRADE_OVERLAP_MS, TRADE_SETTLE_MS, WINDOW_MS, history_start
from trade_reports import TradeQuery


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

    def test_refresh_extends_cached_range_and_recovers_delayed_fills(self):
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
        late = {'symbol': 'ETHUSDC', 'id': 3, 'orderId': 30, 'time': old_end - 20_000}
        recent = {'symbol': 'ETHUSDC', 'id': 4, 'orderId': 40, 'time': old_end - 5_000}
        cache.save_history('trade', 'ETHUSDC', [trade_row(recent)], start, old_end, covered=True)
        client.get.side_effect = lambda endpoint, **params: [late, recent]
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
        self.assertEqual(params['startTime'], old_end + 1 - TRADE_OVERLAP_MS)
        self.assertEqual(params['endTime'], new_end - TRADE_SETTLE_MS)
        self.assertEqual(params['limit'], LIMIT)
        records = cache.read_records(('trade',), 'ETHUSDC', start, new_end)
        self.assertCountEqual([row['id'] for row in records], ['2', '3', '4'])
        self.assertEqual(cache.ranges('trade', 'ETHUSDC', start, new_end), [(start, new_end - TRADE_SETTLE_MS)])

    def test_cached_page_filters_before_slicing_and_does_not_schedule_sync(self):
        now = 1_800_000_000_000
        start, end = history_start(now, 7), now - TRADE_SETTLE_MS
        client, cache = Mock(), Cache(':memory:')
        client.exchange_ms.return_value = now
        gateway = Gateway(client, cache)
        self.addCleanup(gateway.close)
        rows = [trade_row({'symbol': 'BTCUSDT', 'id': i, 'orderId': str(10 ** 20 + i), 'time': end - i,
                           'side': 'BUY' if i % 2 else 'SELL', 'price': str(i * 10)})
                for i in range(1, 8)]
        cache.save_history('trade', 'BTCUSDT', rows, start, end, covered=True)
        cache.save_history('trade-symbols', None, [], start, end - 1000, covered=True)
        query = TradeQuery.from_params({'page': ['2'], 'limit': ['2'], 'side': ['BUY'],
                                        'filter.price': ['≥ 30'], 'sort': ['price'], 'order': ['asc']})

        _, result = gateway.read_trades(None, '7day', query=query, request_history=False)

        self.assertEqual(result['pagination'], {'page': 2, 'pages': 2, 'limit': 2, 'total': 3})
        self.assertEqual([row['id'] for row in result['data']], ['7'])
        self.assertEqual(result['latestTradeAt'], end - 1)
        self.assertEqual(result['history']['coveredRanges']['trade'], [(start, end - 1000)])
        self.assertEqual(result['history']['missingRanges'], [(end - 999, end)])
        self.assertEqual(gateway.history.jobs, {})
        client.get.assert_not_called()

    def test_statistics_groups_by_beijing_period_and_commission_asset(self):
        def stamp(utc):
            return int(datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).timestamp() * 1000)

        before = stamp('2026-11-29T15:59:59')
        monday = stamp('2026-11-29T16:00:00')
        december = stamp('2026-11-30T16:00:00')
        cache = Cache(':memory:')
        self.addCleanup(cache.close)
        rows = [trade_row({'symbol': 'BTCUSDT', 'id': ident, 'orderId': 10 + ident, 'time': when,
                           'quoteQty': value, 'realizedPnl': value, 'commission': fee, 'commissionAsset': asset})
                for ident, when, value, fee, asset in ((1, before, '0.3', '0.01', 'USDT'),
                    (2, monday, '0.1', '0.02', 'USDT'), (3, december, '0.2', '0.03', 'BNB'))]
        cache.save_history('trade', 'BTCUSDT', rows, before, december, covered=True)
        query = TradeQuery.from_params({})

        daily, _ = cache.read_trade_statistics(before, december, None, query, 'day')
        weekly, _ = cache.read_trade_statistics(before, december, None, query, 'week')
        monthly, _ = cache.read_trade_statistics(before, december, None, query, 'month')
        by_symbol, _ = cache.read_trade_statistics(before, december, None, query, 'symbol')

        self.assertEqual([row['period'] for row in daily], ['2026-12-01', '2026-11-30', '2026-11-29'])
        self.assertEqual([row['period'] for row in weekly], ['2026-11-30', '2026-11-23'])
        self.assertEqual([row['period'] for row in monthly], ['2026-12', '2026-11'])
        self.assertEqual((weekly[0]['quoteQty'], weekly[0]['realizedPnl']), ('0.3', '0.3'))
        self.assertEqual(weekly[0]['fees'], [{'asset': 'BNB', 'amount': '0.03'}, {'asset': 'USDT', 'amount': '0.02'}])
        self.assertEqual((by_symbol[0]['period'], by_symbol[0]['count']), (None, 3))

    def test_statistics_sort_uses_group_totals_and_stable_ties(self):
        cache = Cache(':memory:')
        self.addCleanup(cache.close)
        end = 1_800_000_000_000
        start = end - DAY_MS
        for symbol, stamp, profits in [('AAAUSDT', start, ['-2']), ('AAAUSDT', end, ['-5', '-5']),
                                       ('BBBUSDT', end, ['-2']), ('CCCUSDT', end, [None])]:
            rows = [trade_row({'symbol': symbol, 'id': stamp + index, 'orderId': 1,
                               'time': stamp, 'realizedPnl': profit}) for index, profit in enumerate(profits)]
            cache.save_history('trade', symbol, rows, start, end, covered=True)

        def groups(**options):
            query = TradeQuery.from_params({name: [value] for name, value in options.items()}, statistics=True)
            rows, _ = cache.read_trade_statistics(start, end, None, query, 'day')
            return [(row['symbol'], row['realizedPnl']) for row in rows]

        older, newer = ('AAAUSDT', '-2'), ('AAAUSDT', '-10')
        other, missing = ('BBBUSDT', '-2'), ('CCCUSDT', None)
        self.assertEqual(groups(), [newer, other, missing, older])
        self.assertEqual(groups(sort='time', order='asc'), [older, newer, other, missing])
        self.assertEqual(groups(sort='symbol'), [missing, other, newer, older])
        self.assertEqual(groups(sort='count', order='asc'), [other, missing, older, newer])
        self.assertEqual(groups(sort='realizedPnl'), [other, older, newer, missing])
        self.assertEqual(groups(sort='realizedPnl', order='asc', page='2', limit='2'), [older, missing])

    def test_shared_ranges_reports_only_time_covered_for_every_symbol(self):
        cache = Cache(':memory:')
        cache.save_history('trade', 'BTCUSDC', [], 100, 300, covered=True)
        cache.save_history('trade', 'ETHUSDC', [], 200, 400, covered=True)
        cache.save_history('trade', 'ETHUSDC', [], 500, 600, covered=True)
        cache.save_history('trade', None, [], 100, 700, covered=True)
        self.assertEqual(cache.ranges('trade', 'BTCUSDC', 0, 700), [(100, 300)])
        self.assertEqual(cache.shared_ranges('trade', ['BTCUSDC', 'ETHUSDC'], 0, 700), [(200, 300)])
        cache.close()
