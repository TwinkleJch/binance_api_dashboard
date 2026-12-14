"""用 SQLite 保存最近读数、委托、成交和历史查询区间。"""

import json
import sqlite3
import threading
from contextlib import closing
from decimal import Decimal

from trade_reports import (CommissionTotals, DecimalSum, decimal_compare, read_trade_page,
                           read_trade_statistics)


ORDER_GROUPS = ('ordinary', 'conditional')
OPEN_STATUSES = {'NEW', 'PARTIALLY_FILLED', 'TRIGGERING', 'EXECUTING'}
DAY_MS = 86_400_000
ALL_SYMBOLS = ''


def dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def order_row(kind, row):
    conditional = kind == 'conditional'
    stamp = int(row['createTime' if conditional else 'time'])
    return {
        'kind': kind,
        'id': str(row['algoId' if conditional else 'orderId']),
        'symbol': row['symbol'],
        'side': row.get('side'),
        'positionSide': row.get('positionSide'),
        'type': row.get('orderType' if conditional else 'type'),
        'status': row['algoStatus' if conditional else 'status'],
        'price': row.get('price'),
        'triggerPrice': row.get('triggerPrice' if conditional else 'stopPrice'),
        'origQty': row.get('quantity' if conditional else 'origQty'),
        'executedQty': row.get('actualQty' if conditional else 'executedQty'),
        'avgPrice': row.get('actualPrice' if conditional else 'avgPrice'),
        'reduceOnly': row.get('reduceOnly'),
        'closePosition': row.get('closePosition'),
        'time': stamp,
        'updateTime': int(row.get('updateTime') or stamp),
    }


def trade_row(row):
    stamp = int(row['time'])
    return {**row, 'kind': 'trade', 'id': str(row['id']), 'orderId': str(row['orderId']),
            'time': stamp, 'updateTime': stamp}


def stream_rows(event):
    row = event['o']
    conditional = event['e'] == 'ALGO_UPDATE'
    stamp = int(event.get('T') or row.get('T') or event['E'])
    order = {
        'kind': 'conditional' if conditional else 'ordinary',
        'id': str(row['aid' if conditional else 'i']),
        'symbol': row['s'],
        'side': row.get('S'),
        'positionSide': row.get('ps'),
        'type': row.get('o'),
        'status': row['X'],
        'price': row.get('p'),
        'triggerPrice': row.get('tp' if conditional else 'sp'),
        'origQty': row.get('q'),
        'executedQty': row.get('aq' if conditional else 'z'),
        'avgPrice': row.get('ap'),
        'reduceOnly': row.get('R'),
        'closePosition': row.get('cp'),
        'time': stamp,
        'updateTime': stamp,
    }
    if conditional or row.get('x') != 'TRADE' or not Decimal(row.get('l', '0')):
        return order, None
    trade = trade_row({
        'id': row['t'], 'orderId': row['i'], 'symbol': row['s'],
        'side': row['S'], 'positionSide': row.get('ps'),
        'qty': row['l'], 'price': row['L'], 'quoteQty': str(Decimal(row['l']) * Decimal(row['L'])),
        'commission': row.get('n'), 'commissionAsset': row.get('N'), 'realizedPnl': row.get('rp'),
        'maker': row.get('m'), 'buyer': row['S'] == 'BUY', 'time': int(row.get('T') or stamp),
    })
    return order, trade


def record_key(row):
    return row['kind'], row['symbol'], row['id']


def apply_order(orders, row):
    key = record_key(row)
    old = orders.get(key)
    if old and old['updateTime'] > row['updateTime']:
        return
    if row['status'] in OPEN_STATUSES:
        orders[key] = row
    else:
        orders.pop(key, None)


def intersect_ranges(left, right):
    overlap = []
    i = j = 0
    while i < len(left) and j < len(right):
        first = max(left[i][0], right[j][0])
        last = min(left[i][1], right[j][1])
        if first <= last:
            overlap.append((first, last))
        if left[i][1] < right[j][1]:
            i += 1
        else:
            j += 1
    return overlap


def missing_ranges(covered, start, end):
    for first, last in covered:
        if first > start:
            yield start, first - 1
        start = last + 1
    if start <= end:
        yield start, end


class Cache:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.create_aggregate('decimal_sum', 1, DecimalSum)
        self.db.create_aggregate('commission_totals', 2, CommissionTotals)
        self.db.create_collation('DECIMAL', decimal_compare)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS snapshots (
                name TEXT PRIMARY KEY, as_of INTEGER NOT NULL, json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS records (
                kind TEXT NOT NULL, symbol TEXT NOT NULL, id TEXT NOT NULL,
                created INTEGER NOT NULL, updated INTEGER NOT NULL, json TEXT NOT NULL,
                PRIMARY KEY (kind, symbol, id)
            );
            CREATE INDEX IF NOT EXISTS records_by_time ON records (kind, symbol, created);
            CREATE INDEX IF NOT EXISTS records_by_period ON records (kind, created, symbol);
            CREATE TABLE IF NOT EXISTS coverage (
                kind TEXT NOT NULL, symbol TEXT NOT NULL,
                first_ms INTEGER NOT NULL, last_ms INTEGER NOT NULL,
                PRIMARY KEY (kind, symbol, first_ms)
            );
        ''')
        previous = self.snapshot('open-orders')
        self.open_orders = {record_key(row): row for row in previous['data']} if previous else {}
        self.order_changes = None

    def close(self):
        with self.lock:
            self.db.close()

    def snapshot(self, name):
        with self.lock, closing(self.db.execute('SELECT as_of, json FROM snapshots WHERE name = ?', (name,))) as query:
            row = query.fetchone()
            return {'asOf': row[0], 'data': json.loads(row[1])} if row else None

    def _save_snapshot(self, name, stamp, data):
        self.db.execute('REPLACE INTO snapshots VALUES (?, ?, ?)', (name, stamp, dumps(data)))

    def save_snapshot(self, name, stamp, data):
        with self.lock, self.db:
            self._save_snapshot(name, stamp, data)

    def save_account(self, stamp, account, positions):
        with self.lock, self.db:
            self._save_snapshot('account', stamp, account)
            self._save_snapshot('positions', stamp, positions)

    def begin_order_sync(self):
        with self.lock:
            self.order_changes = {}

    def finish_order_sync(self, rows=None, stamp=None):
        with self.lock:
            changes, self.order_changes = self.order_changes, None
            if rows is None:
                return
            with self.db:
                current = {}
                for row in rows:
                    merged = self._merge(row, historical=True)
                    if merged['updateTime'] == row['updateTime'] or merged['status'] in OPEN_STATUSES:
                        current[record_key(row)] = merged
                for row in changes.values():
                    apply_order(current, row)
                self._save_snapshot('open-orders', stamp, list(current.values()))
            self.open_orders = current

    def apply_event(self, order, trade):
        with self.lock:
            stamp = order['updateTime']
            with self.db:
                merged = self._merge(order)
                if trade is not None:
                    self._merge(trade)
                if merged['updateTime'] != stamp:
                    return
                current = self.open_orders.copy()
                apply_order(current, merged)
                previous = self.snapshot('open-orders')
                if previous is not None:
                    self._save_snapshot('open-orders', previous['asOf'], list(current.values()))
            self.open_orders = current
            if self.order_changes is not None:
                self.order_changes[record_key(merged)] = merged

    def read_open_orders(self, symbol):
        with self.lock:
            snapshot = self.snapshot('open-orders')
            rows = [row for row in self.open_orders.values() if symbol is None or row['symbol'] == symbol]
            rows.sort(key=lambda row: row['updateTime'], reverse=True)
            return (snapshot['asOf'] if snapshot else None), rows

    def _merge(self, row, *, historical=False):
        key = record_key(row)
        found = self.db.execute('SELECT json FROM records WHERE kind=? AND symbol=? AND id=?', key).fetchone()
        if found is not None:
            old = json.loads(found[0])
            if old['updateTime'] > row['updateTime']:
                merged = {**row, **{field: value for field, value in old.items() if value is not None}}
            else:
                merged = {**old, **{field: value for field, value in row.items() if value is not None}}
            merged['time'] = row['time'] if historical else min(old['time'], row['time'])
        else:
            merged = row
        self.db.execute('REPLACE INTO records VALUES (?, ?, ?, ?, ?, ?)',
                        (*key, merged['time'], merged['updateTime'], dumps(merged)))
        return merged

    def ranges(self, kind, symbol, start, end):
        scope = symbol or ALL_SYMBOLS
        with self.lock:
            rows = self.db.execute('''
                SELECT first_ms, last_ms FROM coverage
                WHERE kind=? AND symbol=? AND last_ms>=? AND first_ms<=? ORDER BY first_ms
            ''', (kind, scope, start, end)).fetchall()
        merged = []
        for first, last in rows:
            first, last = max(start, first), min(end, last)
            if merged and first <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], last))
            else:
                merged.append((first, last))
        return merged

    def shared_ranges(self, kind, symbols, start, end):
        symbols = tuple(dict.fromkeys(symbols))
        if not symbols:
            return []
        placeholders = ', '.join('?' for _ in symbols)
        with self.lock:
            rows = self.db.execute(f'''
                SELECT symbol, first_ms, last_ms FROM coverage
                WHERE kind=? AND symbol IN ({placeholders})
                AND last_ms>=? AND first_ms<=? ORDER BY symbol, first_ms
            ''', (kind, *symbols, start, end)).fetchall()
        coverage = {symbol: [] for symbol in symbols}
        for symbol, first, last in rows:
            first, last = max(start, first), min(end, last)
            ranges = coverage[symbol]
            if ranges and first <= ranges[-1][1] + 1:
                ranges[-1] = (ranges[-1][0], max(ranges[-1][1], last))
            else:
                ranges.append((first, last))
        if any(not ranges for ranges in coverage.values()):
            return []
        shared = coverage[symbols[0]]
        for symbol in symbols[1:]:
            shared = intersect_ranges(shared, coverage[symbol])
            if not shared:
                break
        return shared

    def save_history(self, kind, symbol, rows, start, end, *, covered):
        with self.lock, self.db:
            for row in rows:
                self._merge(row, historical=True)
            if covered:
                scope = symbol or ALL_SYMBOLS
                bounds = self.db.execute('''
                    SELECT MIN(first_ms), MAX(last_ms) FROM coverage
                    WHERE kind=? AND symbol=? AND last_ms>=? AND first_ms<=?
                ''', (kind, scope, start - 1, end + 1)).fetchone()
                if bounds[0] is not None:
                    self.db.execute('''
                        DELETE FROM coverage WHERE kind=? AND symbol=? AND last_ms>=? AND first_ms<=?
                    ''', (kind, scope, start - 1, end + 1))
                    start, end = min(start, bounds[0]), max(end, bounds[1])
                self.db.execute('INSERT INTO coverage VALUES (?, ?, ?, ?)', (kind, scope, start, end))

    def trade_activity(self, start, end):
        with self.lock, closing(self.db.execute('''
            SELECT symbol, COUNT(*), MAX(created) FROM records WHERE kind = 'trade' AND created BETWEEN ? AND ?
            GROUP BY symbol ORDER BY COUNT(*) DESC, symbol
        ''', (start, end))) as query:
            return query.fetchall()

    def read_trade_page(self, start, end, symbol, query):
        with self.lock:
            return read_trade_page(self.db, start, end, symbol, query)

    def read_trade_statistics(self, start, end, symbol, query, bucket):
        with self.lock:
            return read_trade_statistics(self.db, start, end, symbol, query, bucket)

    def read_records(self, kinds, symbol, start, end):
        placeholders = ', '.join('?' for _ in kinds)
        symbol_clause = ' AND symbol=?' if symbol is not None else ''
        params = (*kinds, start, end) if symbol is None else (*kinds, start, end, symbol)
        with self.lock:
            result = self.db.execute(f'''
                SELECT json FROM records WHERE kind IN ({placeholders})
                AND created BETWEEN ? AND ?{symbol_clause} ORDER BY updated DESC, id DESC
            ''', params).fetchall()
        return [json.loads(row[0]) for row in result]

    def unfinished_order_times(self, kind, symbol, start, end):
        placeholders = ', '.join('?' for _ in OPEN_STATUSES)
        with self.lock:
            result = self.db.execute(f'''
                SELECT DISTINCT created FROM records WHERE kind=? AND symbol=? AND created BETWEEN ? AND ?
                AND json_extract(json, '$.status') IN ({placeholders})
            ''', (kind, symbol, start, end, *OPEN_STATUSES)).fetchall()
        return [stamp for stamp, in result]
