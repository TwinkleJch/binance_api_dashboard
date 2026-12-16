"""按成交记录和当前持仓生成可复核的净持仓曲线。"""

from decimal import Decimal, InvalidOperation


def _numeric_id(value):
    text = str(value)
    return (0, int(text)) if text.isdigit() else (1, text)


def _signed_quantity(row):
    quantity = Decimal(str(row['qty']))
    return quantity if row['side'] == 'BUY' else -quantity


def build_trade_review(trades, symbol, positions, position_as_of, position_stale, history_complete):
    start, end = trades['from'], trades['to']
    fills = []
    for row in trades['data']:
        try:
            stamp = int(row['time'])
            price = Decimal(str(row['price']))
            quantity = Decimal(str(row['qty']))
            if (stamp <= 0 or not price.is_finite() or not quantity.is_finite() or price <= 0 or quantity <= 0 or
                    row.get('side') not in ('BUY', 'SELL')):
                continue
            fills.append({**row, 'time': stamp, 'priceValue': price, 'quantityValue': quantity})
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
    fills.sort(key=lambda row: (row['time'], _numeric_id(row.get('id', ''))))

    current = sum(
        (
            Decimal(str(row['positionAmt']))
            for row in positions
            if row.get('symbol') == symbol
        ),
        Decimal(0),
    )
    anchor = position_as_of
    position_available = (
        bool(history_complete) and not position_stale and len(fills) == len(trades['data']) and
        anchor is not None and start <= anchor <= end
    )
    baseline = None
    steps = []
    running = None
    if position_available:
        change_through_anchor = sum(
            (_signed_quantity(row) for row in fills if row['time'] <= anchor),
            Decimal(0),
        )
        baseline = current - change_through_anchor
        running = baseline

    grouped = {}
    ordered_keys = []
    for row in fills:
        order_id = str(row.get('orderId', ''))
        key = ('order', order_id, row['side']) if order_id.isdigit() else ('trade', str(row.get('id', '')))
        order = grouped.get(key)
        if order is None:
            order = {
                'key': ':'.join(key),
                'orderId': order_id if order_id.isdigit() else None,
                'side': row['side'],
                'quantityValue': Decimal(0),
                'value': Decimal(0),
                'firstTime': row['time'],
                'time': row['time'],
                'before': running,
                'after': running,
                'tradeIds': [],
                'lastId': str(row.get('id', '')),
            }
            grouped[key] = order
            ordered_keys.append(key)
        order['quantityValue'] += row['quantityValue']
        order['value'] += row['quantityValue'] * row['priceValue']
        order['time'] = row['time']
        order['tradeIds'].append(str(row.get('id', '')))
        order['lastId'] = str(row.get('id', ''))
        if position_available:
            running += _signed_quantity(row)
            order['after'] = running
            steps.append({'time': row['time'], 'position': format(running, 'f')})

    markers = []
    for key in ordered_keys:
        order = grouped[key]
        marker = {
            'key': order['key'],
            'orderId': order['orderId'],
            'side': order['side'],
            'quantity': format(order['quantityValue'], 'f'),
            'averagePrice': format(order['value'] / order['quantityValue'], 'f'),
            'firstTime': order['firstTime'],
            'time': order['time'],
            'tradeCount': len(order['tradeIds']),
            'tradeIds': order['tradeIds'],
        }
        if position_available:
            marker['before'] = format(order['before'], 'f')
            marker['after'] = format(order['after'], 'f')
        markers.append(marker)

    last_ids = {order['key']: order['lastId'] for order in grouped.values()}
    markers.sort(key=lambda row: (row['time'], _numeric_id(last_ids[row['key']])))
    return {
        'symbol': symbol,
        'period': trades['period'],
        'from': start,
        'to': end,
        'asOf': trades.get('latestTradeAt'),
        'positionAsOf': anchor,
        'positionStale': bool(position_stale),
        'positionAvailable': position_available,
        'historyComplete': bool(history_complete),
        'currentPosition': format(current, 'f') if anchor is not None else None,
        'baseline': format(baseline, 'f') if baseline is not None else None,
        'trades': markers,
        'steps': steps,
        'count': len(trades['data']),
        'history': trades['history'],
    }
