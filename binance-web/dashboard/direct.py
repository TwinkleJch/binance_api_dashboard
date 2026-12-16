"""直接向币安查询合约、委托和成交。"""

from decimal import Decimal

from .records import (
    ORDER_LABELS,
    RECORD_PERIODS,
    first_value,
    normalize_order,
    normalize_trade,
    now_text,
    open_orders_payload,
    time_text,
)


HISTORY_WINDOW_MS = 7 * 24 * 60 * 60 * 1000 - 1
HISTORY_START_GUARD_MS = 60 * 1000
HISTORY_PAGE_LIMIT = 1000
HISTORY_MAX_PAGES_PER_WINDOW = 100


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
