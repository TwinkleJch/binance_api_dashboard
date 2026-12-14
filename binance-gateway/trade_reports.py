"""在 SQLite 中筛选、分页及汇总 U 本位成交。"""

import json
import math
import re
from dataclasses import dataclass
from decimal import Context, Decimal, InvalidOperation


BEIJING_TIME = "strftime('%Y-%m-%d %H:%M:%S', created / 1000, 'unixepoch', '+8 hours')"
BUCKETS = {
    'day': f'substr({BEIJING_TIME}, 1, 10)',
    'week': f"date({BEIJING_TIME}, '-6 days', 'weekday 1')",
    'month': f'substr({BEIJING_TIME}, 1, 7)',
    'symbol': 'NULL',
}
NUMERIC_FIELDS = ('price', 'quoteQty', 'qty', 'realizedPnl', 'commission')
FILTER_FIELDS = ('symbol', 'time', *NUMERIC_FIELDS, 'orderId')
SORT_FIELDS = (*FILTER_FIELDS, 'side')
STATISTICS_SORT_FIELDS = ('period', 'time', 'symbol', 'count', 'quoteQty', 'realizedPnl')
NUMBER_TOKEN = r'-?(?:\d+(?:\.\d*)?|\.\d+)'
COMPARISON = re.compile(rf'(>=|<=|>|<|=)\s*({NUMBER_TOKEN})')
RANGE = re.compile(rf'({NUMBER_TOKEN})\s*\.\.\s*({NUMBER_TOKEN})')


class DecimalSum:
    def __init__(self):
        self.total = Decimal(0)
        self.complete = True
        self.context = Context(prec=50)

    def step(self, value):
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            self.complete = False
            return
        if amount.is_finite():
            self.total = self.context.add(self.total, amount)
        else:
            self.complete = False

    def finalize(self):
        return format(self.total, 'f') if self.complete else None


class CommissionTotals:
    def __init__(self):
        self.totals = {}

    def step(self, asset, value):
        asset = asset or ''
        if asset not in self.totals:
            self.totals[asset] = DecimalSum()
        self.totals[asset].step(value)

    def finalize(self):
        return json.dumps([{'asset': asset or None, 'amount': total.finalize()}
                           for asset, total in sorted(self.totals.items())])


@dataclass(frozen=True)
class TradeQuery:
    page: int
    limit: int
    side: str
    sort: str
    order: str
    filters: dict

    @classmethod
    def from_params(cls, params, *, statistics=False):
        def first(key, default):
            return params.get(key, [default])[0]

        sort_fields = STATISTICS_SORT_FIELDS if statistics else SORT_FIELDS
        default_sort = 'period' if statistics else 'time'
        page, limit = first('page', '1'), first('limit', '50')
        side, sort, order = first('side', 'all'), first('sort', default_sort), first('order', 'desc')
        if not re.fullmatch(r'[1-9][0-9]{0,8}', page) or not re.fullmatch(r'[1-9][0-9]{0,2}', limit) or int(limit) > 200:
            raise ValueError('page 必须为正整数，limit 可选 1 至 200。')
        if side not in ('all', 'BUY', 'SELL') or sort not in sort_fields or order not in ('asc', 'desc'):
            raise ValueError('成交排序或方向参数无效。')
        filters = {field: first('filter.' + field, '').strip().lower() for field in FILTER_FIELDS}
        if any(len(value) > 80 for value in filters.values()):
            raise ValueError('单个成交筛选条件最多 80 个字符。')
        return cls(int(page), int(limit), side, sort, order, {key: value for key, value in filters.items() if value})


def json_field(field):
    return f"json_extract(json, '$.{field}')"


def decimal_compare(left, right):
    left_value, right_value = Decimal(left), Decimal(right)
    return (left_value > right_value) - (left_value < right_value)


def numeric_filter(field, query):
    value = json_field(field)
    normalized = query.replace('≥', '>=').replace('≤', '<=').replace(',', '')
    interval = RANGE.fullmatch(normalized)
    comparison = COMPARISON.fullmatch(normalized)
    number = f"CAST(NULLIF({value}, '') AS REAL)"
    if interval:
        limits = tuple(map(float, interval.groups()))
        if all(map(math.isfinite, limits)):
            return f'{number} BETWEEN ? AND ?', limits
    if comparison:
        sign, operand = comparison.groups()
        target = float(operand)
        if math.isfinite(target):
            return f'{number} {sign} ?', (target,)
    raw = f'instr(CAST({value} AS TEXT), ?) > 0'
    if field == 'commission':
        return f"({raw} OR instr(lower({json_field('commissionAsset')}), ?) > 0)", (normalized, query)
    return raw, (normalized,)


def trade_where(start, end, symbol, query):
    clauses, values = ["kind = 'trade'", 'created BETWEEN ? AND ?'], [start, end]
    if symbol is not None:
        clauses.append('symbol = ?')
        values.append(symbol)
    if query.side != 'all':
        clauses.append(f"{json_field('side')} = ?")
        values.append(query.side)
    for field, value in query.filters.items():
        if field in NUMERIC_FIELDS:
            predicate, args = numeric_filter(field, value)
        elif field == 'symbol':
            position = f"CASE {json_field('positionSide')} WHEN 'LONG' THEN '多仓' WHEN 'SHORT' THEN '空仓' ELSE '' END"
            predicate, args = f'(instr(lower(symbol), ?) > 0 OR instr({position}, ?) > 0)', (value, value)
        elif field == 'time':
            predicate = f'instr({BEIJING_TIME}, ?) > 0'
            args = (value.replace('t', ' ').removesuffix('+08:00'),)
        else:
            predicate, args = f"instr({json_field('orderId')}, ?) > 0", (value,)
        clauses.append(predicate)
        values.extend(args)
    return ' AND '.join(clauses), values


def trade_order(query):
    direction = query.order.upper()
    if query.sort == 'time':
        return f'created {direction}, length(id) {direction}, id {direction}, symbol'
    if query.sort == 'symbol':
        primary = f'symbol {direction}'
    elif query.sort in NUMERIC_FIELDS:
        value = f"NULLIF({json_field(query.sort)}, '')"
        primary = f'({value} IS NULL), CAST({value} AS REAL) {direction}'
    elif query.sort == 'orderId':
        value = json_field('orderId')
        primary = f'length({value}) {direction}, {value} {direction}'
    else:
        primary = f"{json_field('side')} {direction}"
    return f'{primary}, created DESC, length(id) DESC, id DESC, symbol'


def pagination(query, total):
    pages = max(1, (total + query.limit - 1) // query.limit)
    return {'page': min(query.page, pages), 'limit': query.limit, 'pages': pages, 'total': total}


def read_trade_page(db, start, end, symbol, query):
    where, values = trade_where(start, end, symbol, query)
    total, = db.execute(f'SELECT COUNT(*) FROM records WHERE {where}', values).fetchone()
    page = pagination(query, total)
    rows = db.execute(f'''
        SELECT json FROM records WHERE {where} ORDER BY {trade_order(query)}
        LIMIT ? OFFSET ?
    ''', (*values, query.limit, (page['page'] - 1) * query.limit)).fetchall()
    return [json.loads(raw) for raw, in rows], page


def read_trade_statistics(db, start, end, symbol, query, bucket):
    where, values = trade_where(start, end, symbol, query)
    grouping = f'{BUCKETS[bucket]} AS period, symbol'
    groups = f'SELECT {grouping} FROM records WHERE {where} GROUP BY period, symbol'
    total, = db.execute(f'SELECT COUNT(*) FROM ({groups})', values).fetchone()
    page = pagination(query, total)
    direction = query.order.upper()
    if query.sort in ('period', 'time'):
        ordering = f'period {direction}, symbol'
    elif query.sort == 'symbol':
        ordering = f'symbol {direction}, period DESC'
    elif query.sort == 'count':
        ordering = f'count {direction}, period DESC, symbol'
    elif query.sort in ('quoteQty', 'realizedPnl'):
        ordering = f'({query.sort} IS NULL), {query.sort} COLLATE DECIMAL {direction}, period DESC, symbol'
    else:
        raise ValueError('成交统计排序字段无效。')
    rows = db.execute(f'''
        SELECT {grouping}, COUNT(*) AS count, decimal_sum({json_field('quoteQty')}) AS quoteQty,
               decimal_sum({json_field('realizedPnl')}) AS realizedPnl,
               commission_totals({json_field('commissionAsset')}, {json_field('commission')})
        FROM records WHERE {where} GROUP BY period, symbol
        ORDER BY {ordering} LIMIT ? OFFSET ?
    ''', (*values, query.limit, (page['page'] - 1) * query.limit)).fetchall()
    return [{'period': period, 'symbol': name, 'count': count, 'quoteQty': amount,
             'realizedPnl': pnl, 'fees': json.loads(fees)}
            for period, name, count, amount, pnl, fees in rows], page
