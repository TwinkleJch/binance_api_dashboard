"""管理看板数据源、缓存和查询重试。"""

import threading
import time
from collections import Counter
from decimal import InvalidOperation

from binance_positions import BinanceReader, QueryError, load_credentials
from binance_um_snapshot import build_snapshot, read_cross_account

from .direct import fetch_open_orders, fetch_orders, fetch_symbols, fetch_trades
from .gateway_records import GatewayRecords
from .records import ORDER_LABELS, RECORD_PERIODS, time_text


POLL_SECONDS = 10


class AccountFeed:
    def __init__(self):
        self.gateway = GatewayRecords()
        self.lock = threading.Lock()
        self.symbol_lock = threading.Lock()
        self.open_orders_lock = threading.Lock()
        self.history_lock = threading.Lock()
        self.retry_at = 0
        self.symbol_retry_at = 0
        self.open_orders_retry_at = 0
        self.open_orders_error = None
        self.account_backoff_until = 0
        self.history_retry_at = 0
        self.reader = None
        self.symbol_reader = None
        self.open_orders_reader = None
        self.history_reader = None
        self.account = None
        self.scenario = None
        self.symbols = None
        self.open_orders = None
        self.record_cache = {}

    def _fetch(self, fetch, *args):
        try:
            if self.reader is None:
                self.reader = BinanceReader(*load_credentials())
            return 200, fetch(self.reader, *args)
        except QueryError as error:
            failure = (503, {'error': str(error)})
            if error.code in (418, 429, -1003):
                # 任一接口触发币安限频后，两个页面共同退避。
                self.account_backoff_until = time.monotonic() + 180
                self.account = failure
            if error.code in (-2014, -2015, -1022, 'credentials'):
                self.reader = None
            return failure
        except (KeyError, TypeError, InvalidOperation):
            return 503, {'error': '币安返回的账户或试算字段不完整。'}
        except ValueError as error:
            return 503, {'error': str(error)}

    def read(self, *, scenario=False, force=False):
        gateway = self.gateway.read_live(scenario, force)
        if gateway is not None:
            return gateway
        # 网关尚未启动时沿用独立 REST 读取。
        with self.lock:
            now = time.monotonic()
            if now >= self.account_backoff_until and (force or now >= self.retry_at):
                self.account = self._fetch(read_cross_account)
                self.scenario = None
                self.retry_at = time.monotonic() + POLL_SECONDS
            status, payload = self.account
            if status == 200:
                payload, balance_rows = payload
                if scenario:
                    if self.scenario is None:
                        self.scenario = self._fetch(build_snapshot, payload, balance_rows)
                    status, payload = self.scenario
            due = max(self.retry_at, self.account_backoff_until)
            return status, {**payload, 'source': 'rest', 'refreshAfterMs': max(300, round(1000 * (due - time.monotonic())))}

    def read_orders(self, symbol, period='3month', force=False):
        gateway = self.gateway.read_history('orders', symbol, period, force)
        if gateway is not None:
            return gateway
        if symbol is None:
            return 200, self._cached_orders(period)
        return self._read_records('orders', (symbol, period), fetch_orders, force)

    def _cached_orders(self, period):
        end = int(time.time() * 1000)
        start, stop = time_text(end - RECORD_PERIODS[period] + 1), time_text(end)
        result = {'symbol': None, 'period': period, 'source': 'rest', 'history': 'cached'}
        entries = [data for (kind, _, _), (_, data) in self.record_cache.copy().items() if kind == 'orders']
        for group in ORDER_LABELS:
            rows = {}
            for data in entries:
                for row in data[group + 'History']:
                    if not (start <= (row['time'] or '') <= stop):
                        continue
                    key = row['symbol'], row['id']
                    old = rows.get(key)
                    if old is None or (row['updateTime'] or row['time']) >= (old['updateTime'] or old['time']):
                        rows[key] = row
            result[group + 'History'] = list(rows.values())
            result[group + 'Open'] = []
        return result

    def read_symbols(self):
        gateway = self.gateway.read_symbols()
        if gateway is not None:
            return gateway
        with self.symbol_lock:
            now = time.monotonic()
            if self.symbols is not None and now < self.symbol_retry_at:
                status, payload = self.symbols
                return status, {**payload, 'refreshAfterMs': max(300, round(1000 * (self.symbol_retry_at - now)))}
            try:
                if self.symbol_reader is None:
                    self.symbol_reader = BinanceReader(*load_credentials())
                payload = fetch_symbols(self.symbol_reader)
                self.symbols = (200, payload)
                self.symbol_retry_at = time.monotonic() + 60
            except QueryError as error:
                if error.code in (-2014, -2015, -1022, 'credentials'):
                    self.symbol_reader = None
                if self.symbols is not None:
                    status, cached = self.symbols
                    return status, {**cached, 'stale': True, 'refreshAfterMs': 10000}
                return 503, {'error': str(error), 'refreshAfterMs': 10000}
            except (KeyError, TypeError, InvalidOperation, ValueError):
                return 503, {'error': '币安返回的合约筛选字段不完整。', 'refreshAfterMs': 10000}
            status, payload = self.symbols
            return status, {**payload, 'refreshAfterMs': max(300, round(1000 * (self.symbol_retry_at - time.monotonic())))}

    def read_open_orders(self, force=False):
        gateway = self.gateway.read_open_orders(force)
        if gateway is not None:
            return gateway
        with self.open_orders_lock:
            now = time.monotonic()
            if now < self.open_orders_retry_at and (self.open_orders_error or not force):
                return self._open_orders_result()
            try:
                if self.open_orders_reader is None:
                    self.open_orders_reader = BinanceReader(*load_credentials())
                self.open_orders = fetch_open_orders(self.open_orders_reader)
                self.open_orders_error = None
                delay = 15
            except QueryError as error:
                if error.code in (-2014, -2015, -1022, 'credentials'):
                    self.open_orders_reader = None
                self.open_orders_error = str(error)
                delay = 180 if error.code in (418, 429, -1003) else 5
            except (KeyError, TypeError, InvalidOperation, ValueError):
                self.open_orders_error = '币安返回的当前委托字段不完整。'
                delay = 5
            self.open_orders_retry_at = time.monotonic() + delay
            return self._open_orders_result()

    def _open_orders_result(self):
        delay = max(300, round(1000 * (self.open_orders_retry_at - time.monotonic())))
        meta = {'refreshAfterMs': delay, 'error': self.open_orders_error}
        if self.open_orders is None:
            return 503, meta
        return 200, {**self.open_orders, **meta, 'stale': bool(self.open_orders_error)}

    def read_trades(self, symbol, period, force=False, *, options=None, statistics=False):
        options = options or {}
        gateway = self.gateway.read_trades(symbol, period, force, options, statistics=statistics)
        if gateway is not None:
            return gateway
        if statistics:
            return 503, {'error': '成交统计使用网关的 SQLite 缓存。请先启动本机网关。'}
        if symbol is None:
            return 200, self._cached_trades(period)
        key = (symbol, period)
        if not force and options.get('sync') == '0':
            cached = self.record_cache.get(('trades', *key))
            if cached is None:
                return 200, self._cached_trades(period, symbol)
            status, data = 200, {**cached[1], 'stale': time.monotonic() >= cached[0]}
        else:
            status, data = self._read_records('trades', key, fetch_trades, force)
        if status == 200:
            latest = max((row['timeMs'] for row in data['trades']), default=None)
            data = {**data, 'latestTradeAt': time_text(latest), 'symbols': self._cached_trades(period)['symbols']}
        return status, data

    def read_review(self, symbol, period, force=False, *, sync=True):
        gateway = self.gateway.read_review(symbol, period, force, sync=sync)
        if gateway is not None:
            return gateway
        # 先读持仓锚点，再取成交区间，避免用成交列表之后的持仓回推。
        position_status, live = self.read()
        sampled = live.get('positions') if position_status == 200 else None
        positions = [{'symbol': row['symbol'], 'qty': row['qty']} for row in sampled or ()]
        position_stale = (sampled is None or live.get('stale') or live.get('reconciling')
                          or live.get('privateConnected') is False)
        options = {'sync': '1' if sync else '0'}
        if symbol is None:
            options.update(page='1', limit='1')
        status, trades = self.read_trades(symbol, period, force, options=options)
        if status != 200:
            return status, trades

        rows = trades['trades']
        history_complete = False
        if symbol and not trades.get('stale') and not trades.get('truncated'):
            if trades['source'] == 'gateway':
                gaps = trades.get('missingRangesMs')
                history_complete = gaps == []
                if gaps and not position_stale and trades.get('streamConnected'):
                    # 连续的用户数据流补足最近一次 REST 核对之后的区间。
                    since = self.gateway.trade_stream_since()
                    history_complete = since is not None and all(first >= since for first, _ in gaps)
            else:
                history_complete = trades.get('history') != 'cached'

        payload = {key: value for key, value in trades.items()
                   if key not in ('trades', 'pagination', 'missingRangesMs')}
        if symbol:
            fields = ('id', 'orderId', 'side', 'price', 'qty', 'timeMs')
            payload['trades'] = [{field: row[field] for field in fields} for row in rows]
        else:
            newest = max(rows, key=lambda row: row['timeMs'], default=None)
            payload['latestSymbol'] = newest['symbol'] if newest else None
            payload['count'] = trades.get('pagination', {}).get('total', len(rows))

        position_at = (live.get('asOfMs') or live.get('asOf')) if sampled is not None else None
        return 200, {**payload, 'historyComplete': history_complete, 'positions': positions,
                     'positionAsOf': position_at, 'positionStale': bool(position_stale),
                     'positionError': live.get('error') if position_status != 200 else None}

    def _cached_trades(self, period, symbol=None):
        end = time.time_ns() // 1_000_000
        start = end - RECORD_PERIODS[period] + 1
        rows = {}
        for (kind, _, _), (_, data) in self.record_cache.copy().items():
            if kind != 'trades':
                continue
            for trade in data['trades']:
                if start <= trade['timeMs'] <= end:
                    rows[(trade['symbol'], trade['id'])] = trade
        counts = Counter(symbol for symbol, _ in rows)
        symbols = [{'symbol': symbol, 'count': counts[symbol]}
                   for symbol in sorted(counts, key=lambda symbol: (-counts[symbol], symbol))]
        selected = list(rows.values()) if symbol is None else [row for row in rows.values() if row['symbol'] == symbol]
        latest = max((row['timeMs'] for row in selected), default=None)
        return {'symbol': symbol, 'period': period, 'source': 'rest', 'history': 'cached',
                'from': time_text(start), 'to': time_text(end), 'asOf': time_text(end),
                'latestTradeAt': time_text(latest),
                'trades': selected, 'count': len(selected), 'symbols': symbols}

    def _read_records(self, kind, key, fetch, force=False):
        cache_key = (kind, *key)
        with self.history_lock:
            now = time.monotonic()
            cached = self.record_cache.get(cache_key)
            if not force and cached and now < cached[0]:
                return 200, {**cached[1], 'refreshAfterMs': max(300, round(1000 * (cached[0] - now)))}
            if now < self.history_retry_at:
                if cached:
                    return 200, {**cached[1], 'stale': True,
                                 'refreshAfterMs': max(300, round(1000 * (self.history_retry_at - now)))}
                return 503, {'error': '查询请求触发了币安限频，请稍后重试。',
                             'refreshAfterMs': round(1000 * (self.history_retry_at - now))}
            try:
                if self.history_reader is None:
                    self.history_reader = BinanceReader(*load_credentials())
                payload = {**fetch(self.history_reader, *key), 'source': 'rest'}
                ttl = 15 if kind == 'orders' else 60
                expiry = time.monotonic() + ttl
                self.record_cache[cache_key] = (expiry, payload)
                if len(self.record_cache) > 12:
                    self.record_cache.pop(next(iter(self.record_cache)))
                return 200, {**payload, 'refreshAfterMs': ttl * 1000}
            except QueryError as error:
                if error.code in (418, 429, -1003):
                    self.history_retry_at = time.monotonic() + 180
                if error.code in (-2014, -2015, -1022, 'credentials'):
                    self.history_reader = None
                if cached:
                    return 200, {**cached[1], 'stale': True,
                                 'refreshAfterMs': max(300, round(1000 * (self.history_retry_at - time.monotonic())))}
                return 503, {'error': str(error),
                             'refreshAfterMs': max(0, round(1000 * (self.history_retry_at - time.monotonic())))}
            except (KeyError, TypeError, InvalidOperation):
                return 503, {'error': '币安返回的委托或成交字段不完整。'}
            except ValueError as error:
                return 503, {'error': str(error)}
