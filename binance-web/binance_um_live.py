"""在本机提供币安 U 本位全仓实时看板。"""

import json
import re
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from binance_positions import BinanceReader, QueryError, load_credentials
from binance_um_snapshot import build_snapshot, cross_account_sample, read_cross_account, scenario_sample


HOST, PORT = '127.0.0.1', 8765
GATEWAY_PORT = 8766
PAGE = Path(__file__).with_name('binance-um-scenario.html')
RISK_FORMAT = PAGE.with_name('risk-format.js')
ICON = PAGE.with_name('binance-um-icon.png')
POLL_SECONDS = 10
RECORD_PERIODS = {
    '7day': 7 * 24 * 60 * 60 * 1000,
    '1month': 30 * 24 * 60 * 60 * 1000,
    '3month': 90 * 24 * 60 * 60 * 1000,
}
TRADE_QUERY_KEYS = ('page', 'limit', 'side', 'sort', 'order', 'sync',
                    'filter.symbol', 'filter.time', 'filter.price', 'filter.quoteQty',
                    'filter.qty', 'filter.realizedPnl', 'filter.commission', 'filter.orderId')
HISTORY_WINDOW_MS = 7 * 24 * 60 * 60 * 1000 - 1
HISTORY_START_GUARD_MS = 60 * 1000
HISTORY_PAGE_LIMIT = 1000
HISTORY_MAX_PAGES_PER_WINDOW = 100
SYMBOL_RE = re.compile(r'^[A-Z0-9_]{1,30}$')
BEIJING = timezone(timedelta(hours=8))


def time_text(milliseconds):
    try:
        return datetime.fromtimestamp(int(milliseconds) / 1000, BEIJING).isoformat(timespec='seconds')
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def now_text():
    return datetime.now(BEIJING).isoformat(timespec='seconds')


def first_value(row, *names, default='—'):
    for name in names:
        value = row.get(name)
        if value is not None and value != '':
            return value
    return default


def order_amount(price, quantity):
    try:
        price, quantity = Decimal(str(price)), Decimal(str(quantity))
    except InvalidOperation:
        return None
    if price.is_finite() and quantity.is_finite() and price > 0 and quantity > 0:
        return format(price * quantity, 'f')
    return None


def normalize_order(row, kind):
    update_time = first_value(row, 'updateTime', 'workingTime', default=0)
    price = first_value(row, 'price', 'algoPrice')
    quantity = first_value(row, 'origQty', 'quantity')
    return {
        'kind': kind,
        'id': str(first_value(row, 'orderId', 'algoId')),
        'symbol': first_value(row, 'symbol'),
        'side': first_value(row, 'side'),
        'positionSide': first_value(row, 'positionSide'),
        'type': first_value(row, 'type', 'orderType', 'algoType'),
        'status': first_value(row, 'status', 'algoStatus'),
        'price': price,
        'triggerPrice': first_value(row, 'stopPrice', 'triggerPrice'),
        'origQty': quantity,
        'amount': order_amount(price, quantity),
        'executedQty': first_value(row, 'executedQty', 'executedQuantity', 'actualQty', default='0'),
        'avgPrice': first_value(row, 'avgPrice', default='—'),
        'reduceOnly': bool(row.get('reduceOnly', False)),
        'closePosition': bool(row.get('closePosition', False)),
        'time': time_text(first_value(row, 'time', 'createTime', default=0)),
        'updateTime': time_text(update_time) if update_time else None,
    }


def normalize_trade(row):
    stamp = int(first_value(row, 'time', default=0))
    return {
        'id': str(first_value(row, 'id', 'tradeId')),
        'orderId': str(first_value(row, 'orderId')),
        'symbol': first_value(row, 'symbol'),
        'side': first_value(row, 'side'),
        'positionSide': first_value(row, 'positionSide'),
        'price': first_value(row, 'price'),
        'qty': first_value(row, 'qty'),
        'quoteQty': first_value(row, 'quoteQty'),
        'realizedPnl': first_value(row, 'realizedPnl'),
        'commission': first_value(row, 'commission'),
        'commissionAsset': first_value(row, 'commissionAsset'),
        'buyer': bool(row.get('buyer', False)),
        'maker': bool(row.get('maker', False)),
        'time': time_text(stamp),
        'timeMs': stamp,
    }


def fetch_history(reader, endpoint, symbol, period, end, id_field, time_fields):
    start = end - RECORD_PERIODS[period] + 1
    if period == '3month':
        # 普通委托历史边界不接受正好从九十天边界开始的时间戳。留一分钟余量避免请求被拒绝。
        start += HISTORY_START_GUARD_MS
    rows = []
    windows = 0
    truncated = False
    window_start = start
    while window_start <= end:
        window_end = min(end, window_start + HISTORY_WINDOW_MS)
        params = {'symbol': symbol, 'startTime': window_start, 'endTime': window_end,
                  'limit': HISTORY_PAGE_LIMIT}
        cursor = None
        pages = 0
        while True:
            if cursor is not None:
                params[id_field] = cursor
            page = reader.get(endpoint, **params)
            if not isinstance(page, list):
                raise ValueError('历史记录格式异常')
            pages += 1
            event_times = [int(first_value(row, *time_fields, default=0)) for row in page]
            if event_times and min(event_times) > window_end:
                break
            rows.extend(row for row, stamp in zip(page, event_times) if window_start <= stamp <= window_end)
            if len(page) < HISTORY_PAGE_LIMIT:
                break
            ids = [int(row[id_field]) for row in page if row.get(id_field) is not None]
            next_cursor = max(ids) + 1 if ids else None
            if next_cursor is None or (cursor is not None and next_cursor <= cursor):
                truncated = True
                break
            if pages >= HISTORY_MAX_PAGES_PER_WINDOW:
                truncated = True
                break
            cursor = next_cursor
        windows += 1
        window_start = window_end + 1
    unique = {}
    for row in rows:
        unique[str(row.get(id_field, ''))] = row
    ordered = sorted(unique.values(), key=lambda row: int(first_value(row, *time_fields, default=0)), reverse=True)
    return ordered, start, end, windows, truncated


def fetch_orders(reader, symbol, period):
    end = int(reader.public_get('/fapi/v1/time')['serverTime'])
    ordinary_open = reader.get('/fapi/v1/openOrders', symbol=symbol)
    conditional_open = reader.get('/fapi/v1/openAlgoOrders', symbol=symbol)
    ordinary_history, start, _, windows, ordinary_truncated = fetch_history(
        reader, '/fapi/v1/allOrders', symbol, period, end, 'orderId', ('time',))
    conditional_history, _, _, _, conditional_truncated = fetch_history(
        reader, '/fapi/v1/allAlgoOrders', symbol, period, end, 'algoId', ('createTime', 'time'))
    ordinary_open_rows = [normalize_order(row, '普通委托') for row in ordinary_open]
    conditional_open_rows = [normalize_order(row, '条件委托') for row in conditional_open]
    ordinary_open_ids = {row['id'] for row in ordinary_open_rows}
    conditional_open_ids = {row['id'] for row in conditional_open_rows}
    ordinary_history_rows = [normalize_order(row, '普通委托') for row in ordinary_history
                             if str(row.get('orderId')) not in ordinary_open_ids]
    conditional_history_rows = [normalize_order(row, '条件委托') for row in conditional_history
                                if str(row.get('algoId')) not in conditional_open_ids]
    return {
        'asOf': time_text(end),
        'symbol': symbol,
        'period': period,
        'from': time_text(start),
        'to': time_text(end),
        'windows': windows,
        'truncated': ordinary_truncated or conditional_truncated,
        'ordinaryOpen': ordinary_open_rows,
        'conditionalOpen': conditional_open_rows,
        'ordinaryHistory': ordinary_history_rows,
        'conditionalHistory': conditional_history_rows,
        'count': sum(map(len, (ordinary_open_rows, conditional_open_rows,
                               ordinary_history_rows, conditional_history_rows))),
    }


def order_symbol_counts(orders):
    symbols = {}
    for symbol, kind in orders:
        if not symbol:
            continue
        item = symbols.setdefault(symbol, {'symbol': symbol, 'ordinary': 0, 'conditional': 0})
        item[kind] += 1
    return sorted(symbols.values(), key=lambda item: (-item['ordinary'] - item['conditional'], item['symbol']))


ORDER_LABELS = {'ordinary': '普通委托', 'conditional': '条件委托'}


def open_orders_payload(rows, as_of, source, **status):
    groups = {label: group for group, label in ORDER_LABELS.items()}
    counts = order_symbol_counts((row['symbol'], groups[row['kind']]) for row in rows)
    return {'asOf': as_of, 'orders': rows, 'symbols': counts, 'source': source, **status}


def public_gateway_order(row):
    return {**row, 'kind': ORDER_LABELS[row['kind']], 'time': time_text(row['time']),
            'updateTime': time_text(row['updateTime']),
            'amount': order_amount(row.get('price'), row.get('origQty'))}


def fetch_open_orders(reader):
    orders = []
    for group, endpoint in (('ordinary', '/fapi/v1/openOrders'),
                            ('conditional', '/fapi/v1/openAlgoOrders')):
        rows = reader.get(endpoint)
        if not isinstance(rows, list):
            raise ValueError('当前委托格式异常')
        orders.extend(normalize_order(row, ORDER_LABELS[group]) for row in rows)
    return open_orders_payload(orders, now_text(), 'rest')


def listed_symbols(exchange):
    return {row['symbol'] for row in exchange['symbols'] if row.get('status') == 'TRADING'}


def symbol_options(symbols, active):
    return [{'symbol': symbol, 'active': symbol in active}
            for symbol in sorted(symbols, key=lambda symbol: (symbol not in active, symbol))]


def fetch_symbols(reader):
    positions = reader.get('/fapi/v3/positionRisk')
    exchange = reader.public_get('/fapi/v1/exchangeInfo')
    active = {row['symbol'] for row in positions if Decimal(row['positionAmt'])}
    return {'asOf': now_text(), 'symbols': symbol_options(listed_symbols(exchange), active)}


def fetch_trades(reader, symbol, period):
    duration = RECORD_PERIODS[period]
    end = int(reader.public_get('/fapi/v1/time')['serverTime'])
    start = end - duration + 1
    rows = []
    windows = 0
    truncated = False
    window_start = start
    while window_start <= end:
        window_end = min(end, window_start + HISTORY_WINDOW_MS)
        from_id = None
        pages = 0
        while True:
            params = {'symbol': symbol, 'startTime': window_start, 'endTime': window_end, 'limit': 1000}
            if from_id is not None:
                params = {'symbol': symbol, 'fromId': from_id, 'limit': HISTORY_PAGE_LIMIT}
            page = reader.get('/fapi/v1/userTrades', **params)
            if not isinstance(page, list):
                raise ValueError('成交记录格式异常')
            pages += 1
            event_times = [int(row.get('time', 0)) for row in page]
            if event_times and min(event_times) > window_end:
                break
            rows.extend(row for row, stamp in zip(page, event_times) if window_start <= stamp <= window_end)
            if len(page) < 1000:
                break
            ids = [int(row['id']) for row in page if 'id' in row]
            next_id = max(ids) + 1 if ids else None
            if next_id is None or (from_id is not None and next_id <= from_id):
                truncated = True
                break
            if pages >= HISTORY_MAX_PAGES_PER_WINDOW:
                truncated = True
                break
            from_id = next_id
        windows += 1
        window_start = window_end + 1
    unique = {}
    for row in rows:
        key = (row.get('id'), row.get('orderId'), row.get('time'), row.get('price'), row.get('qty'))
        unique[key] = row
    trades = sorted(unique.values(), key=lambda row: (int(row.get('time', 0)), int(row.get('id', 0))), reverse=True)
    return {
        'asOf': time_text(end),
        'symbol': symbol,
        'period': period,
        'from': time_text(start),
        'to': time_text(end),
        'windows': windows,
        'truncated': truncated,
        'toMs': end,
        'count': len(trades),
        'trades': [normalize_trade(row) for row in trades],
    }


class GatewayRecords:
    def __init__(self):
        self.seen = False

    def _get(self, endpoint, *, timeout=1.5, **params):
        path = endpoint + ('?' + urlencode(params) if params else '')
        connection = HTTPConnection(HOST, GATEWAY_PORT, timeout=timeout)
        try:
            connection.request('GET', path)
            response = connection.getresponse()
            payload = json.load(response)
            if not isinstance(payload, dict):
                raise ValueError('gateway response')
            self.seen = True
            if response.status in (400, 404, 409, 503):
                return response.status, payload
            if response.status != 200:
                return 503, {'error': payload.get('error') or '本机网关正在准备数据。'}
            return 200, payload
        except ConnectionRefusedError:
            if not self.seen:
                return None
            return 503, {'error': '本机网关已断开。'}
        except (OSError, HTTPException, ValueError):
            return 503, {'error': '本机网关暂时无法读取。'}
        finally:
            connection.close()

    def _put(self, endpoint, payload, *, timeout=1.5):
        connection = HTTPConnection(HOST, GATEWAY_PORT, timeout=timeout)
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        try:
            connection.request(
                'PUT', endpoint, body=body,
                headers={'Content-Type': 'application/json; charset=utf-8'},
            )
            response = connection.getresponse()
            result = json.load(response)
            if not isinstance(result, dict):
                raise ValueError('gateway response')
            self.seen = True
            if response.status in (200, 400):
                return response.status, result
            return 503, {'error': result.get('error') or '本机网关暂时无法保存设置。'}
        except ConnectionRefusedError:
            if not self.seen:
                return None
            return 503, {'error': '本机网关已断开。'}
        except (OSError, HTTPException, ValueError):
            return 503, {'error': '本机网关暂时无法保存设置。'}
        finally:
            connection.close()

    def read_symbols(self):
        result = self._get('/v1/symbols')
        if result is not None and result[0] == 404:
            return None
        return result

    def _live_payload(self, raw):
        try:
            data, balances = cross_account_sample(raw['account'], raw['positions'], raw['marginTypes'],
                                                  raw['multiAssets'], time_text(raw['asOf']))
        except ValueError as error:
            return 503, {'error': str(error)}
        except (KeyError, TypeError, InvalidOperation):
            return 503, {'error': '币安账户样本不完整，正在等待校准。'}
        reference = raw['reference']
        live_risk = raw.get('liveRisk')
        valuation = None
        if live_risk is None:
            try:
                valuation = scenario_sample(data, balances, reference['tiers'], reference['rates'])
            except (KeyError, TypeError, InvalidOperation):
                pass
        inputs = reference.get('status')
        if inputs is None and data['positions']:
            inputs = {key: {'asOf': None, 'validUntil': None, 'stale': True, 'error': None}
                      for key in ('rates', 'tiers')}
        return 200, {**data, 'asOfMs': raw['asOf'], 'source': 'gateway', 'valuation': valuation,
                     'marketReady': raw['marketReady'] and (live_risk is not None or valuation is not None),
                     'marketUntil': raw['marketUntil'],
                     'referenceStatus': inputs or {},
                     'stale': raw['stale'], 'error': raw['error'], 'reconciling': raw['reconciling'],
                     'privateConnected': raw['privateConnected'], 'liveRisk': live_risk}

    def read_live(self, scenario=False, force=False):
        options = {'refresh': 1, 'wait': 1, 'timeout': 5} if force else {}
        if scenario:
            result = self._get('/v1/scenario', **options)
            if result is None or result[0] != 404:
                return result
        result = self._get('/v1/live', **options)
        if result is None or result[0] != 200:
            return result
        status, data = self._live_payload(result[1])
        if not scenario or status != 200:
            return status, data
        if data['valuation'] is None:
            return 503, {'error': '网关正在读取折算价或维持保证金档位。', 'refreshAfterMs': 1500,
                         'referenceStatus': data['referenceStatus']}
        account_stale = data['stale'] or data['reconciling'] or not data['privateConnected']
        return 200, {**data['valuation'], 'referenceStatus': data['referenceStatus'], 'accountStale': account_stale,
                     'stale': account_stale or any(item['stale'] for item in data['referenceStatus'].values()),
                     'error': data['error'], 'source': 'gateway'}

    def read_settings(self):
        return self._get('/v1/settings')

    def write_settings(self, payload, *, if_unsaved=False):
        endpoint = '/v1/settings?if_unsaved=1' if if_unsaved else '/v1/settings'
        return self._put(endpoint, payload)

    def read_updates(self, cursor):
        result = self._get('/v1/updates', timeout=22, cursor=cursor)
        if result is None:
            return 503, {'error': '本机网关尚未启动。'}
        status, payload = result
        if status == 200 and 'live' in payload:
            raw = payload['live']
            if raw['status'] == 200:
                live_status, data = self._live_payload(raw['data'])
            else:
                live_status, data = raw['status'], raw['data']
            payload['live'] = {'ok': live_status == 200, 'data': data}
        return status, payload

    def read_open_orders(self, force=False):
        options = {'refresh': 1, 'timeout': 25} if force else {}
        result = self._get('/v1/open-orders', **options)
        if result is None or result[0] != 200:
            return result
        _, data = result
        return 200, open_orders_payload([public_gateway_order(row) for row in data['data']],
                                        time_text(data['asOf']), 'gateway',
                                        stale=data['stale'], error=data.get('error'))

    def read_review(self, symbol, period, force=False, *, sync=True):
        if symbol is None:
            return None
        params = {'symbol': symbol, 'period': period, 'sync': '1' if sync else '0'}
        if force:
            params['refresh'] = 1
        result = self._get('/v1/review', **params)
        if result is None or result[0] == 404:
            return None
        if result[0] != 200:
            return result
        _, review = result
        history = review.get('history') or {}
        ranges = (review.get('coveredRanges') or {}).get('trade', [])
        status = review.get('historyStatus') or history.get('state')
        return 200, {
            **review,
            'source': 'gateway',
            'fromMs': review.get('from'),
            'toMs': review.get('to'),
            'latestTradeAt': review.get('asOf'),
            'history': status,
            'historyDetails': history,
            'error': history.get('error') or review.get('streamError'),
            'pending': status in ('queued', 'loading'),
            'stale': status == 'error' or review.get('streamConnected') is False,
            'truncated': status == 'partial',
            'coveredRanges': ranges,
            'missingRanges': review.get('missingRanges', []),
            'checkedThrough': history.get('checkedThrough'),
            'symbolCount': history.get('symbolCount'),
        }

    def read_history(self, kind, symbol, period, force=False):
        if kind == 'trades':
            return self.read_trades(symbol, period, force, options={})
        params = {'period': period}
        if symbol is not None:
            params['symbol'] = symbol
        if force:
            params['refresh'] = 1
        result = self._get('/v1/' + kind, **params)
        if result is None or result[0] != 200:
            return result
        _, data = result
        history = data['history']
        rows = data['data']
        covered = min((max((last for _, last in ranges), default=0)
                       for ranges in history['coveredRanges'].values()), default=0)
        payload = {
            'symbol': symbol, 'period': period, 'source': 'gateway',
            'from': time_text(data['from']), 'to': time_text(data['to']),
            'asOf': time_text(covered) if covered else None,
            'history': history['state'], 'error': history.get('error'),
            'pending': history['state'] in ('queued', 'loading'),
            'stale': history['state'] == 'error', 'truncated': history['state'] == 'partial',
        }
        params = {'symbol': symbol} if symbol is not None else {}
        _, open_orders = self._get('/v1/open-orders', **params) or (503, {})
        current = open_orders.get('data')
        if current is None:
            current = [row for row in rows if row.get('current')]
        payload['asOf'] = payload['asOf'] or time_text(open_orders.get('asOf'))
        payload['stale'] = payload['stale'] or open_orders.get('stale', 'data' not in open_orders)
        payload['error'] = payload['error'] or open_orders.get('error')
        for group in ORDER_LABELS:
            open_rows = [row for row in current if row['kind'] == group]
            open_keys = {(row['symbol'], row['id']) for row in open_rows}
            past_rows = [row for row in rows if row['kind'] == group
                         and (row['symbol'], row['id']) not in open_keys]
            for suffix, records in (('Open', open_rows), ('History', past_rows)):
                payload[group + suffix] = [public_gateway_order(row) for row in records]
        payload['count'] = sum(len(payload[group + suffix]) for group in ('ordinary', 'conditional')
                               for suffix in ('Open', 'History'))
        return 200, payload

    def trade_stream_since(self):
        status, payload = self._get('/health') or (503, {})
        stream = payload.get('stream', {})
        if status == 200 and stream.get('state') == 'connected':
            return stream.get('connectedAt')
        return None

    def read_trades(self, symbol, period, force, options, *, statistics=False):
        params = {**options, 'period': period}
        if symbol is not None:
            params['symbol'] = symbol
        if force:
            params['refresh'] = 1
        endpoint = '/v1/trade-stats' if statistics else '/v1/trades'
        result = self._get(endpoint, **params)
        if result is None or result[0] != 200:
            return result
        _, data = result
        history = data['history']
        coverage = history['coveredRanges']['trade']
        connected = data.get('streamConnected')
        payload = {
            'symbol': symbol, 'period': period, 'source': 'gateway',
            'from': time_text(data['from']), 'to': time_text(data['to']), 'toMs': data['to'],
            'asOf': time_text(data.get('latestTradeAt')), 'latestTradeAt': time_text(data.get('latestTradeAt')),
            'coveredRanges': [[time_text(first), time_text(last)] for first, last in coverage],
            'missingRanges': [[time_text(first), time_text(last)] for first, last in history.get('missingRanges', [])],
            'missingRangesMs': history.get('missingRanges'),
            'checkedThrough': time_text(history.get('checkedThrough')), 'symbolCount': history.get('symbolCount'),
            'history': history['state'], 'error': history.get('error') or (data.get('streamError') if not connected else None),
            'pending': history['state'] in ('queued', 'loading'), 'streamConnected': connected,
            'stale': history['state'] == 'error' or connected is False, 'truncated': history['state'] == 'partial',
            'symbols': data.get('symbols', []),
        }
        rows = data['data'] if statistics else [normalize_trade(row) for row in data['data']]
        if 'pagination' in data:
            payload['pagination'] = data['pagination']
        return 200, {**payload, 'groups' if statistics else 'trades': rows, 'count': len(rows)}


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


class DashboardHandler(BaseHTTPRequestHandler):
    def reply(self, status, content_type, body):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def do_GET(self):
        if self.headers.get('Host') != f'{HOST}:{self.server.server_port}':
            return self.reply(403, 'text/plain', b'Forbidden')
        path = urlsplit(self.path).path
        if path in ('/', '/live', '/scenario', '/orders', '/trades', '/stats', '/review'):
            return self.reply(200, 'text/html; charset=utf-8', PAGE.read_bytes())
        if path == '/risk-format.js':
            return self.reply(200, 'text/javascript; charset=utf-8', RISK_FORMAT.read_bytes())
        if path in ('/favicon.ico', '/' + ICON.name):
            return self.reply(200, 'image/png', ICON.read_bytes())
        order_paths = ('/api/symbols', '/api/order-symbols', '/api/open-orders', '/api/orders')
        views = {'/api/account': 'live', '/api/scenario': 'scenario', '/api/settings': 'settings',
                 '/api/trades': 'trades',
                 '/api/stats': 'stats', '/api/review': 'review', '/api/updates': 'updates'}
        if path not in (*order_paths, *views):
            return self.reply(404, 'text/plain', b'Not found')
        view = 'orders' if path in order_paths else views[path]
        origin = self.headers.get('Origin')
        if (self.headers.get('X-UM-View') != view or
                self.headers.get('Sec-Fetch-Site') not in (None, 'same-origin') or
                origin not in (None, f'http://{HOST}:{self.server.server_port}')):
            return self.reply(403, 'text/plain', b'Forbidden')
        query = parse_qs(urlsplit(self.path).query)
        symbol = query.get('symbol', [None])[0]
        period = query.get('period', ['3month'])[0]
        force = query.get('refresh', ['0'])[0] == '1'
        if symbol is not None and (not SYMBOL_RE.fullmatch(symbol) or symbol != symbol.upper()):
            return self.reply(400, 'text/plain', b'Invalid symbol')
        if path == '/api/updates':
            status, data = self.server.feed.gateway.read_updates(query.get('cursor', [''])[0])
        elif path == '/api/settings':
            result = self.server.feed.gateway.read_settings()
            if result is None:
                return self.reply(503, 'application/json; charset=utf-8',
                                  '{"error":"本机网关尚未启动。"}'.encode('utf-8'))
            status, data = result
        elif path == '/api/account':
            status, data = self.server.feed.read(force=force)
        elif path == '/api/scenario':
            status, data = self.server.feed.read(scenario=True, force=force)
        elif path == '/api/symbols':
            status, data = self.server.feed.read_symbols()
        elif path in ('/api/order-symbols', '/api/open-orders'):
            status, data = self.server.feed.read_open_orders(force)
            if path == '/api/order-symbols':
                data = {key: value for key, value in data.items() if key != 'orders'}
        elif path == '/api/orders':
            if period not in RECORD_PERIODS:
                return self.reply(400, 'text/plain', b'Invalid order query')
            status, data = self.server.feed.read_orders(symbol, period, force)
        elif period not in RECORD_PERIODS:
            return self.reply(400, 'text/plain', b'Invalid trade query')
        elif path == '/api/review':
            sync = query.get('sync') != ['0']
            status, data = self.server.feed.read_review(symbol, period, force, sync=sync)
        else:
            statistics = path == '/api/stats'
            keys = (*TRADE_QUERY_KEYS, 'bucket') if statistics else TRADE_QUERY_KEYS
            options = {key: query[key][0] for key in keys if key in query}
            status, data = self.server.feed.read_trades(symbol, period, force, options=options, statistics=statistics)
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8')
        self.reply(status, 'application/json; charset=utf-8', body)

    def do_PUT(self):
        path = urlsplit(self.path).path
        if path != '/api/settings':
            return self.reply(404, 'text/plain', b'Not found')
        if (self.headers.get('Host') != f'{HOST}:{self.server.server_port}' or
                self.headers.get('X-UM-View') != 'settings' or
                self.headers.get('Sec-Fetch-Site') not in (None, 'same-origin') or
                self.headers.get('Origin') not in (
                    None, f'http://{HOST}:{self.server.server_port}',
                )):
            return self.reply(403, 'text/plain', b'Forbidden')
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0 or length > 65_536:
                raise ValueError
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return self.reply(400, 'application/json; charset=utf-8',
                              '{"error":"请求体不是有效的 JSON 设置。"}'.encode('utf-8'))
        if not isinstance(payload, dict):
            return self.reply(400, 'application/json; charset=utf-8',
                              '{"error":"设置必须是 JSON 对象。"}'.encode('utf-8'))
        query = parse_qs(urlsplit(self.path).query)
        result = self.server.feed.gateway.write_settings(
            payload, if_unsaved=query.get('if_unsaved') == ['1'],
        )
        if result is None:
            return self.reply(503, 'application/json; charset=utf-8',
                              '{"error":"本机网关尚未启动。"}'.encode('utf-8'))
        status, data = result
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8')
        return self.reply(status, 'application/json; charset=utf-8', body)

    def log_message(self, *_):
        pass


def main():
    try:
        with ThreadingHTTPServer((HOST, PORT), DashboardHandler) as server:
            server.feed = AccountFeed()
            print(f'实时看板  http://{HOST}:{PORT}/live', flush=True)
            server.serve_forever()
    except OSError as error:
        print(f'无法启动看板（{error}）。请检查端口 {PORT} 是否已在使用。', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
