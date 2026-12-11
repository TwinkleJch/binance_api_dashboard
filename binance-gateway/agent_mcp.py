"""为本机 Agent 暴露网关已有的只读看板能力。"""

import json
import math
import re
from decimal import Decimal

from history import PERIODS
from trade_reports import BUCKETS, TradeQuery


PROTOCOL_VERSION = '2025-11-25'
SUPPORTED_PROTOCOL_VERSIONS = {
    '2025-11-25',
    '2025-06-18',
    '2025-03-26',
}
SYMBOL_PATTERN = re.compile(r'[A-Z0-9_]{1,30}')
FILTER_FIELDS = (
    'symbol', 'time', 'price', 'quoteQty', 'qty', 'realizedPnl', 'commission', 'orderId',
)
TRADE_SORT_FIELDS = (
    'symbol', 'time', 'price', 'quoteQty', 'qty', 'realizedPnl', 'commission', 'orderId', 'side',
)
EMPTY_SCHEMA = {'type': 'object', 'properties': {}, 'additionalProperties': False}
PERIOD_SCHEMA = {'type': 'string', 'enum': ['7day', '1month', '3month'], 'default': '3month'}
FILTER_SCHEMA = {
    'type': 'object',
    'properties': {name: {'type': 'string'} for name in FILTER_FIELDS},
    'additionalProperties': False,
}
SCENARIO_ADDITION_SCHEMA = {
    'type': 'object',
    'properties': {
        'symbol': {'type': 'string', 'description': '当前持仓的合约代码'},
        'side': {'type': 'string', 'description': '双向持仓时指定 BOTH、LONG 或 SHORT'},
        'price': {'type': ['string', 'number'], 'description': '模拟加仓成交价'},
        'quantity': {'type': ['string', 'number'], 'description': '模拟加仓数量'},
    },
    'required': ['symbol', 'price', 'quantity'],
    'additionalProperties': False,
}
SCENARIO_STEP_SCHEMA = {
    'type': 'object',
    'properties': {
        'label': {'type': 'string'},
        'prices': {'type': 'object', 'additionalProperties': {'type': ['string', 'number']}},
        'additions': {'type': 'array', 'items': SCENARIO_ADDITION_SCHEMA},
    },
    'additionalProperties': False,
}
TRADE_QUERY_PROPERTIES = {
    'symbol': {'type': 'string', 'description': '合约代码，省略时查询全部已发现合约'},
    'period': PERIOD_SCHEMA,
    'refresh': {'type': 'boolean', 'default': False, 'description': '强制补查历史缺口'},
    'sync': {'type': 'boolean', 'default': True, 'description': '安排后台补查历史缺口'},
    'page': {'type': 'integer', 'minimum': 1, 'default': 1},
    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200, 'default': 50},
    'side': {'type': 'string', 'enum': ['all', 'BUY', 'SELL'], 'default': 'all'},
    'sort': {'type': 'string', 'enum': list(TRADE_SORT_FIELDS), 'default': 'time'},
    'order': {'type': 'string', 'enum': ['asc', 'desc'], 'default': 'desc'},
    'filters': FILTER_SCHEMA,
}


def _tool(name, description, properties=None, required=(), *, read_only=True):
    annotations = {
        'readOnlyHint': read_only,
        'destructiveHint': False,
        'idempotentHint': True,
        'openWorldHint': read_only,
    }
    return {
        'name': name,
        'description': description,
        'inputSchema': {
            'type': 'object',
            'properties': properties or {},
            'required': list(required),
            'additionalProperties': False,
        },
        'annotations': annotations,
    }


TOOLS = [
    _tool('get_gateway_health', '读取网关、账户快照、私有数据流和行情的就绪状态。'),
    _tool('get_live_overview', '读取账户、非零持仓和实时风险。liveRisk.valuationBasis 区分标记价估算与账户采样，marketError 说明回退原因。', {
        'refresh': {'type': 'boolean', 'default': False},
        'wait': {'type': 'boolean', 'default': False, 'description': '配合 refresh 等待账户重新校准，最多约 4 秒'},
    }),
    _tool('get_risk_settings', '读取看板和 Agent 共用的起始缓冲与入金线。'),
    _tool('save_risk_settings', '保存看板和 Agent 共用的起始缓冲与入金线，金额单位 USD，最多两位小数。传 null 可清空对应值。此操作只改本机设置，不调用币安。', {
        'initialBuffer': {'type': ['string', 'number', 'null']},
        'fundingBuffer': {'type': ['string', 'number', 'null']},
    }, read_only=False),
    _tool('list_symbols', '列出当前可交易合约，以及当前持仓或挂单中的合约。'),
    _tool('get_scenario_snapshot', '读取价格试算基准，要求 U 本位联合保证金且所有非零持仓为全仓。包含账户与行情采样时间、折算价、风险档位和设置。', {
        'refresh': {'type': 'boolean', 'default': False},
        'wait': {'type': 'boolean', 'default': False},
    }),
    _tool('calculate_risk_scenario', '按指定价格和模拟加仓计算仓位、综合成本、盈亏、维保、比率和缓冲。'
          'prices 指定模拟标记价。省略某个加仓合约的标记价时，采用该合约最后一笔模拟成交价。'
          '判断触线时检查 complete 和账户触线字段。', {
        'prices': {'type': 'object', 'additionalProperties': {'type': ['string', 'number']}},
        'additions': {'type': 'array', 'items': SCENARIO_ADDITION_SCHEMA},
    }),
    _tool('calculate_risk_path', '按价格步骤评估起点与每次加仓前后的风险，已模拟的加仓延续到后续步骤。'
          '使用 lineStatus、首次触线步骤及阶段判断结果。步骤 0 代表起点，unknown 表示数据不足。', {
        'steps': {'type': 'array', 'minItems': 1, 'maxItems': 500, 'items': SCENARIO_STEP_SCHEMA},
        'additions': {'type': 'array', 'items': SCENARIO_ADDITION_SCHEMA},
    }, required=('steps',)),
    _tool('get_open_orders', '读取当前普通委托和条件委托。', {
        'symbol': {'type': 'string'},
        'refresh': {'type': 'boolean', 'default': False},
    }),
    _tool('get_order_history', '读取委托历史。指定 symbol 时按需补查该合约，省略时只返回本机已缓存的记录。', {
        'symbol': {'type': 'string'},
        'period': PERIOD_SCHEMA,
        'refresh': {'type': 'boolean', 'default': False},
    }),
    _tool('query_trades', '分页查询成交明细，支持方向、排序和字段筛选。筛选发生在完整选择区间后再分页。金额筛选可用 >=、<=、>、<、= 或 lower..upper。',
          TRADE_QUERY_PROPERTIES),
    _tool('get_trade_statistics', '按北京时间日、周、月或合约汇总成交笔数、成交额、已实现盈亏和分币种手续费。支持与成交明细相同的筛选和分页。', {
        **TRADE_QUERY_PROPERTIES,
        'bucket': {'type': 'string', 'enum': list(BUCKETS), 'default': 'day'},
    }),
    _tool('get_trade_review', '读取看板成交复盘数据，按订单聚合部分成交并提供价格标记、成交前后净持仓、净持仓阶梯和历史覆盖状态。', {
        'symbol': {'type': 'string', 'description': '复盘合约代码'},
        'period': PERIOD_SCHEMA,
        'refresh': {'type': 'boolean', 'default': False},
        'sync': {'type': 'boolean', 'default': True},
    }, required=('symbol',)),
    _tool('wait_for_updates', '等待账户、行情、委托、成交或设置变更，最长约 18 秒。把响应中的 cursor 原样传给下一次调用。', {
        'cursor': {'type': 'string', 'default': ''},
    }),
]
TOOL_BY_NAME = {tool['name']: tool for tool in TOOLS}


def _boolean(arguments, key, default=False):
    value = arguments.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f'{key} 必须是布尔值。')
    return value


def _period(arguments):
    value = arguments.get('period', '3month')
    if not isinstance(value, str) or value not in PERIODS:
        raise ValueError('period 可选 7day、1month、3month。')
    return value


def _symbol(arguments, *, required=False):
    value = arguments.get('symbol')
    if value is None and not required:
        return None
    if not isinstance(value, str) or not SYMBOL_PATTERN.fullmatch(value):
        raise ValueError('symbol 必须是有效的大写合约代码。')
    return value


def _trade_query(arguments):
    values = {
        'page': arguments.get('page', 1),
        'limit': arguments.get('limit', 50),
        'side': arguments.get('side', 'all'),
        'sort': arguments.get('sort', 'time'),
        'order': arguments.get('order', 'desc'),
    }
    filters = arguments.get('filters', {})
    if not isinstance(filters, dict):
        raise ValueError('filters 必须是 JSON 对象。')
    if set(filters) - set(FILTER_FIELDS):
        raise ValueError('filters 包含不支持的字段。')
    if any(not isinstance(value, str) for value in filters.values()):
        raise ValueError('filters 中的筛选条件必须是字符串。')
    for field, value in values.items():
        if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
            raise ValueError(f'{field} 参数无效。')
    params = {key: [str(value)] for key, value in values.items()}
    params.update({f'filter.{key}': [value] for key, value in filters.items()})
    return TradeQuery.from_params(params)


def _validate_arguments(name, arguments):
    if not isinstance(arguments, dict):
        raise ValueError('arguments 必须是 JSON 对象。')
    allowed = set(TOOL_BY_NAME[name]['inputSchema']['properties'])
    if set(arguments) - allowed:
        raise ValueError('arguments 包含不支持的字段。')
    missing = set(TOOL_BY_NAME[name]['inputSchema'].get('required', ())) - set(arguments)
    if missing:
        raise ValueError('缺少必填参数。')


def call_tool(gateway, name, arguments):
    if name not in TOOL_BY_NAME:
        return 404, {'error': '工具不存在。'}
    try:
        _validate_arguments(name, arguments)
        if name == 'get_gateway_health':
            return gateway.health()
        if name == 'get_live_overview':
            return gateway.read_live(
                _boolean(arguments, 'refresh'), wait=_boolean(arguments, 'wait'),
            )
        if name == 'get_risk_settings':
            return gateway.read_settings()
        if name == 'save_risk_settings':
            return gateway.write_settings(arguments)
        if name == 'list_symbols':
            return gateway.read_symbols()
        if name == 'get_scenario_snapshot':
            return gateway.read_scenario(
                _boolean(arguments, 'refresh'), wait=_boolean(arguments, 'wait'),
            )
        if name == 'calculate_risk_scenario':
            return gateway.calculate_scenario(arguments)
        if name == 'calculate_risk_path':
            return gateway.calculate_scenario_path(arguments)
        if name == 'get_open_orders':
            return gateway.read_open_orders(
                _symbol(arguments), _boolean(arguments, 'refresh'),
            )
        if name == 'get_order_history':
            return gateway.read_history(
                'orders', _symbol(arguments), _period(arguments), _boolean(arguments, 'refresh'),
            )
        if name in ('query_trades', 'get_trade_statistics'):
            bucket = None
            if name == 'get_trade_statistics':
                bucket = arguments.get('bucket', 'day')
                if not isinstance(bucket, str) or bucket not in BUCKETS:
                    raise ValueError('bucket 可选 day、week、month、symbol。')
            return gateway.read_trades(
                _symbol(arguments), _period(arguments), _boolean(arguments, 'refresh'),
                query=_trade_query(arguments), bucket=bucket,
                request_history=_boolean(arguments, 'sync', True),
            )
        if name == 'get_trade_review':
            return gateway.read_trade_review(
                _symbol(arguments, required=True), _period(arguments),
                _boolean(arguments, 'refresh'),
                request_history=_boolean(arguments, 'sync', True),
            )
        if name == 'wait_for_updates':
            cursor = arguments.get('cursor', '')
            if not isinstance(cursor, str):
                raise ValueError('cursor 必须是字符串。')
            return gateway.read_updates(cursor)
    except (ValueError, TypeError) as error:
        return 400, {'error': str(error)}
    return 404, {'error': '工具不存在。'}


def _response(request_id, result=None, error=None):
    payload = {'jsonrpc': '2.0', 'id': request_id}
    if error is not None:
        payload['error'] = error
    else:
        payload['result'] = result
    return payload


def _request_id(value):
    if type(value) in (str, int):
        return value
    if isinstance(value, Decimal) and value.is_finite():
        number = float(value)
        if math.isfinite(number):
            return number
    return None


def _tool_call(gateway, params):
    if not isinstance(params, dict) or not isinstance(params.get('name'), str):
        return {'content': [{'type': 'text', 'text': 'tools/call 缺少 name。'}], 'isError': True}
    name = params['name']
    arguments = params.get('arguments', {})
    status, data = call_tool(gateway, name, arguments)
    structured = {'httpStatus': status, 'data': data}
    return {
        'content': [{'type': 'text', 'text': json.dumps(structured, ensure_ascii=False, allow_nan=False)}],
        'structuredContent': structured,
        'isError': status >= 400,
    }


def handle_message(gateway, message):
    request_id = _request_id(message.get('id')) if isinstance(message, dict) else None
    if (not isinstance(message, dict) or message.get('jsonrpc') != '2.0' or
            not isinstance(message.get('method'), str) or ('id' in message and request_id is None)):
        return 200, _response(request_id, error={
            'code': -32600,
            'message': '无效的 JSON-RPC 请求。',
        })

    method = message['method']
    if 'id' not in message:
        return 202, None
    if method == 'initialize':
        params = message.get('params')
        offered = params.get('protocolVersion') if isinstance(params, dict) else None
        version = offered if isinstance(offered, str) and offered in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        result = {
            'protocolVersion': version,
            'capabilities': {'tools': {'listChanged': False}},
            'serverInfo': {'name': 'binance-api-dashboard-gateway', 'version': '1.0.0'},
            'instructions': (
                '账户操作限于读取。仅在用户明确要求时保存本机风险设置。'
                '先从当前持仓确认合约代码和仓位方向。'
                '向用户展示时间时使用北京时间（UTC+8）。'
                '风险回答注明估值基准、账户和行情采样时间及数据状态。'
                'complete 为 false 或触线状态未知时说明无法完整判断。'
            ),
        }
    elif method == 'notifications/initialized' or method.startswith('notifications/'):
        return 202, None
    elif method == 'ping':
        result = {}
    elif method == 'tools/list':
        result = {'tools': TOOLS}
    elif method == 'tools/call':
        params = message.get('params')
        result = _tool_call(gateway, params)
    else:
        return 200, _response(request_id, error={
            'code': -32601,
            'message': '方法不存在。',
        })
    return 200, _response(request_id, result=result)
