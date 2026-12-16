"""按需补查历史，优先读取最新时段，成功区间可跨进程复用。"""

import threading
import time

from exchange.binance_client import BinanceError, epoch_ms
from .cache import DAY_MS, ORDER_GROUPS, missing_ranges, order_row, trade_row


PERIODS = {'7day': 7, '1month': 30, '3month': 90}
ENDPOINTS = {
    'ordinary': '/fapi/v1/allOrders',
    'conditional': '/fapi/v1/allAlgoOrders',
    'trade-symbols': '/fapi/v1/income',
    'trade': '/fapi/v1/userTrades',
}
KINDS = {'orders': ORDER_GROUPS, 'trades': ('trade',)}
WINDOW_MS = 7 * DAY_MS - 1
LIMIT = 1000
TRADE_DISCOVERY = ('trades', None)
TRADE_SYMBOLS = 'trade-symbols'
TRADE_INTERVAL = 300
TRADE_FALLBACK_INTERVAL = 30
TRADE_SETTLE_MS = 2000
TRADE_OVERLAP_MS = 120_000


def history_start(end, days):
    # 九十天窗口留出请求在途的余量。
    return end - days * DAY_MS + 1 + (60_000 if days == 90 else 0)


class History:
    def __init__(self, client, cache, stop, publish):
        self.client = client
        self.cache = cache
        self.stop = stop
        self.publish = publish
        self.ready = threading.Condition()
        self.jobs = {}
        self.stream_connected = False
        self.trade_interval = TRADE_FALLBACK_INTERVAL

    def request(self, group, symbol, days, *, force=False):
        with self.ready:
            key = group, symbol
            job = self.jobs.setdefault(key, {'days': 0, 'due': 0, 'state': 'queued', 'error': None})
            if group == 'orders' and (force or (self.stream_connected and days > job['days'])):
                job['refresh'] = True
            if days > job['days']:
                job['days'] = days
                if job['state'] not in ('loading', 'error'):
                    job['due'] = 0
            if force:
                if job['state'] == 'loading':
                    job['catchUp'] = True
                elif job['state'] != 'error':
                    job['due'] = 0
            if job['state'] != 'loading' and time.monotonic() >= job['due']:
                job['state'] = 'queued'
                job['error'] = None
                self.ready.notify()
            return {'state': job['state'], 'error': job['error']}

    def request_trade_symbols(self, symbols, days, *, force=False):
        states = [self.request('trades', None, days, force=force)]
        states.extend(self.request('trades', symbol, days, force=force) for symbol in symbols)
        return self._combined_status(states, uncovered=False)

    def trade_status(self, symbol, symbols, *, uncovered):
        scopes = (None, *symbols) if symbol is None else (symbol,)
        with self.ready:
            states = [self.jobs[key] for name in scopes if (key := ('trades', name)) in self.jobs]
            return self._combined_status(states, uncovered=uncovered)

    @staticmethod
    def _combined_status(states, *, uncovered):
        names = {job['state'] for job in states}
        state = next((name for name in ('queued', 'loading', 'error', 'partial') if name in names),
                     'cached' if uncovered else 'ready')
        error = next((job['error'] for job in states if job['error']), None)
        return {'state': state, 'error': error}

    def stream_changed(self, connected):
        with self.ready:
            self.stream_connected = connected
            self.trade_interval = TRADE_INTERVAL if connected else TRADE_FALLBACK_INTERVAL
            for key, job in self.jobs.items():
                if key != TRADE_DISCOVERY and (not connected or key[0] == 'trades'):
                    continue
                if connected and key[0] == 'orders':
                    job['refresh'] = True
                if job['state'] == 'loading':
                    job['catchUp'] = True
                elif job['state'] != 'error':
                    job.update(due=0, state='queued')
            self.ready.notify()

    def wake(self):
        with self.ready:
            self.ready.notify_all()

    def run(self):
        while not self.stop.is_set():
            with self.ready:
                if self.stop.is_set():
                    return
                queued = next(((key, job) for key, job in self.jobs.items() if job['state'] == 'queued'), None)
                if queued is None:
                    discovery = self.jobs.get(TRADE_DISCOVERY)
                    wait = discovery['due'] - time.monotonic() if discovery else None
                    if wait is None or wait > 0:
                        self.ready.wait(timeout=wait)
                        continue
                    queued = TRADE_DISCOVERY, discovery
                key, job = queued
                days = job['days']
                refresh = job.pop('refresh', False)
                job.update(state='loading', error=None)
            state, error, delay = 'ready', None, 60
            try:
                if not self._fetch(*key, days, refresh=refresh):
                    state = 'partial'
                    error = '部分时段达到币安查询上限。'
            except BinanceError as failure:
                state, error, delay = 'error', str(failure), max(15, failure.retry_after)
            except (ValueError, TypeError, KeyError, ArithmeticError):
                state, error, delay = 'error', '币安历史记录字段不完整。', 15
            with self.ready:
                catch_up = job.pop('catchUp', False)
                if refresh and state in ('error', 'partial'):
                    job['refresh'] = True
                if (job['days'] > days or catch_up) and state != 'error':
                    job.update(state='queued', error=None, due=0)
                else:
                    if state == 'ready' and key[0] == 'trades':
                        delay = self.trade_interval
                    job.update(state=state, error=error, due=time.monotonic() + delay)
            self.publish(key[0])

    def _fetch(self, group, symbol, days, *, refresh=False):
        end = self.client.exchange_ms()
        start = history_start(end, days)
        if group == 'trades':
            # 给币安收入记录和成交留出入库时间，最新成交先由私有流送达。
            end -= TRADE_SETTLE_MS
            if symbol is None:
                return self._discover_trade_symbols(start, end, days)
        return self._fetch_windows(KINDS[group], symbol, start, end, refresh=refresh)

    def _fetch_windows(self, kinds, symbol, start, end, *, refresh=False):
        windows = []
        for kind in kinds:
            covered = self.cache.ranges(kind, symbol, start, end)
            gaps = list(missing_ranges(covered, start, end))
            if refresh and covered and kind in ORDER_GROUPS:
                refresh_windows = set()
                for stamp in self.cache.unfinished_order_times(kind, symbol, start, end):
                    if any(first <= stamp <= last for first, last in gaps):
                        continue
                    last = end - ((end - stamp) // WINDOW_MS) * WINDOW_MS
                    refresh_windows.add((max(start, last - WINDOW_MS + 1), last))
                merged = []
                for first, last in sorted((*gaps, *refresh_windows)):
                    if merged and first <= merged[-1][1] + 1:
                        merged[-1] = merged[-1][0], max(merged[-1][1], last)
                    else:
                        merged.append((first, last))
                gaps = merged
            if kind in ('trade', TRADE_SYMBOLS) and covered and gaps:
                # 合并重叠区间，接收已经标记为覆盖的迟到成交或收入。
                overlap_start = max(start, min(covered[-1][1] + 1, end) - TRADE_OVERLAP_MS)
                while gaps and gaps[-1][1] >= overlap_start - 1:
                    overlap_start = min(overlap_start, gaps.pop()[0])
                gaps.append((overlap_start, end))
            for first, last in gaps:
                while first <= last:
                    left = max(first, last - WINDOW_MS + 1)
                    windows.append((last, left, kind))
                    last = left - 1
        complete = True
        for last, first, kind in sorted(windows, reverse=True):
            if self.stop.is_set():
                return False
            complete = self._window(kind, symbol, first, last) and complete
        return complete

    def _discover_trade_symbols(self, start, end, days):
        try:
            return self._fetch_windows((TRADE_SYMBOLS,), None, start, end)
        finally:
            if not self.stop.is_set():
                cached = {symbol for symbol, _, _ in self.cache.trade_activity(start, end)}
                for symbol in sorted(cached | self.known_trade_symbols(start)):
                    self.request('trades', symbol, days, force=True)

    def known_trade_symbols(self, start, reader=None):
        snapshot = (reader or self.cache).snapshot(TRADE_SYMBOLS)
        if not snapshot:
            return set()
        return {symbol for symbol, seen_at in snapshot['data'].items() if seen_at >= start}

    def remember_trade_symbols(self, activities):
        with self.cache.lock:
            snapshot = self.cache.snapshot(TRADE_SYMBOLS)
            known = snapshot['data'] if snapshot else {}
            updates = {symbol: stamp for symbol, stamp in activities.items() if stamp > known.get(symbol, 0)}
            if updates:
                self.cache.save_snapshot(TRADE_SYMBOLS, epoch_ms(), {**known, **updates})

    def _save_income_window(self, page, first, last, *, covered):
        discovered = {}
        for row in page:
            stamp = int(row['time'])
            symbol = row.get('symbol')
            if first <= stamp <= last and isinstance(symbol, str) and symbol:
                discovered[symbol] = max(stamp, discovered.get(symbol, 0))
        if discovered:
            self.remember_trade_symbols(discovered)
        if covered:
            self.cache.save_history(TRADE_SYMBOLS, None, [], first, last, covered=True)

    def _window(self, kind, symbol, first, last):
        if self.stop.is_set():
            return False
        params = {'startTime': first, 'endTime': last, 'limit': LIMIT}
        if kind != TRADE_SYMBOLS:
            if not symbol:
                raise ValueError('历史查询缺少合约代码。')
            params['symbol'] = symbol
        page = self.client.get(ENDPOINTS[kind], **params)
        if not isinstance(page, list):
            raise ValueError('history')
        covered = len(page) < LIMIT
        if kind == TRADE_SYMBOLS:
            self._save_income_window(page, first, last, covered=covered)
        else:
            rows = [trade_row(row) if kind == 'trade' else order_row(kind, row) for row in page]
            rows = [row for row in rows if first <= row['time'] <= last and row['symbol'] == symbol]
            self.cache.save_history(kind, symbol, rows, first, last, covered=covered)
            if rows:
                self.publish('trades' if kind == 'trade' else 'orders')
        if covered or first == last:
            return covered
        # 分割满页区间，保留同一毫秒内的多笔记录。
        middle = (first + last) // 2
        newer = self._window(kind, symbol, middle + 1, last)
        older = self._window(kind, symbol, first, middle)
        return newer and older
