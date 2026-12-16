"""统一网关和币安直连返回的委托、成交及时间格式。"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation


RECORD_PERIODS = {
    '7day': 7 * 24 * 60 * 60 * 1000,
    '1month': 30 * 24 * 60 * 60 * 1000,
    '3month': 90 * 24 * 60 * 60 * 1000,
}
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
