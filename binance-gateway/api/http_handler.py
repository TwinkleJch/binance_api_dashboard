"""处理本机看板和 Agent 的 HTTP 请求。"""

import json
import re
from decimal import Decimal
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

from records.cache import dumps
from records.history import PERIODS
from trades.reports import BUCKETS, TradeQuery

from .agent_mcp import PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS, handle_message


HOST = '127.0.0.1'
SYMBOL_PATTERN = re.compile(r'[A-Z0-9_]{1,30}')


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, payload, extra_headers=None):
        body = dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def local_request_allowed(self):
        host = f'{HOST}:{self.server.server_port}'
        return (self.headers.get('Host') == host and
                self.headers.get('Origin') in (None, 'http://' + host) and
                self.headers.get('Sec-Fetch-Site') in (None, 'none', 'same-origin'))

    def read_json_body(self):
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            return None, 'Content-Length 无效。'
        if length <= 0 or length > 65_536:
            return None, '请求体必须为 1 至 65536 字节。'
        try:
            payload = json.loads(
                self.rfile.read(length).decode('utf-8'),
                parse_float=Decimal,
            )
        except (ValueError, ArithmeticError, RecursionError):
            return None, '请求体不是有效的 UTF-8 JSON。'
        if not isinstance(payload, dict):
            return None, '请求体必须是 JSON 对象。'
        return payload, None

    def do_GET(self):
        if not self.local_request_allowed():
            return self.reply(403, {'error': '仅接受本机客户端请求。'})
        url = urlsplit(self.path)
        gateway = self.server.gateway
        if url.path == '/mcp':
            return self.reply(405, {'error': 'MCP 端点通过 POST 处理请求。'}, {'Allow': 'POST'})
        if url.path in ('/', '/health'):
            return self.reply(*gateway.health())
        if url.path in ('/v1/account', '/v1/positions'):
            return self.reply(*gateway.read_snapshot(url.path.rsplit('/', 1)[1]))
        query = parse_qs(url.query, keep_blank_values=True)
        symbol = query.get('symbol', [None])[0]
        if symbol is not None and not SYMBOL_PATTERN.fullmatch(symbol):
            return self.reply(400, {'error': 'symbol 必须是有效的合约代码。'})
        period = query.get('period', ['3month'])[0]
        force = query.get('refresh', ['0'])[0] == '1'
        if url.path == '/v1/live':
            return self.reply(*gateway.read_live(force, wait=query.get('wait') == ['1']))
        if url.path == '/v1/settings':
            return self.reply(*gateway.read_settings())
        if url.path == '/v1/scenario':
            return self.reply(*gateway.read_scenario(force, wait=query.get('wait') == ['1']))
        if url.path == '/v1/symbols':
            return self.reply(*gateway.read_symbols())
        if url.path == '/v1/updates':
            return self.reply(*gateway.read_updates(query.get('cursor', [''])[0]))
        if url.path == '/v1/open-orders':
            return self.reply(*gateway.read_open_orders(symbol, force))
        if url.path == '/v1/review':
            if period not in PERIODS:
                return self.reply(400, {'error': 'period 可选 7day、1month、3month。'})
            return self.reply(*gateway.read_trade_review(
                symbol, period, force, request_history=query.get('sync') != ['0'],
            ))
        if url.path in ('/v1/orders', '/v1/trades', '/v1/trade-stats'):
            if period not in PERIODS:
                return self.reply(400, {'error': 'period 可选 7day、1month、3month。'})
            if url.path == '/v1/orders':
                return self.reply(*gateway.read_history('orders', symbol, period, force))
            bucket = query.get('bucket', ['day'])[0] if url.path == '/v1/trade-stats' else None
            if bucket is not None and bucket not in BUCKETS:
                return self.reply(400, {'error': '统计周期可选 day、week、month、symbol。'})
            paged = bucket is not None or any(key not in ('period', 'symbol', 'refresh', 'sync') for key in query)
            try:
                trade_query = TradeQuery.from_params(query, statistics=bucket is not None) if paged else None
            except ValueError as error:
                return self.reply(400, {'error': str(error)})
            return self.reply(*gateway.read_trades(symbol, period, force, query=trade_query, bucket=bucket,
                                                   request_history=query.get('sync') != ['0']))
        return self.reply(404, {'error': '接口不存在。'})

    def do_PUT(self):
        if not self.local_request_allowed():
            return self.reply(403, {'error': '仅接受本机客户端请求。'})
        url = urlsplit(self.path)
        if url.path != '/v1/settings':
            return self.reply(404, {'error': '接口不存在。'})
        payload, error = self.read_json_body()
        if error:
            return self.reply(400, {'error': error})
        query = parse_qs(url.query)
        return self.reply(*self.server.gateway.write_settings(payload, if_unsaved=query.get('if_unsaved') == ['1']))

    def do_POST(self):
        if not self.local_request_allowed():
            return self.reply(403, {'error': '仅接受本机客户端请求。'})
        path = urlsplit(self.path).path
        if path == '/mcp':
            protocol_version = self.headers.get('MCP-Protocol-Version')
            if protocol_version is not None and protocol_version not in SUPPORTED_PROTOCOL_VERSIONS:
                return self.reply(400, {'error': 'MCP 协议版本不受支持。'})
            if self.headers.get_content_type() != 'application/json':
                return self.reply(415, {'error': 'MCP 请求必须使用 application/json。'})
            message, error = self.read_json_body()
            if error:
                return self.reply(400, {
                    'jsonrpc': '2.0', 'id': None,
                    'error': {'code': -32700, 'message': error},
                })
            status, response = handle_message(self.server.gateway, message)
            version = protocol_version or PROTOCOL_VERSION
            if message.get('method') == 'initialize' and response and 'result' in response:
                version = response['result']['protocolVersion']
            if status == 202:
                self.send_response(202)
                self.send_header('Content-Length', '0')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('MCP-Protocol-Version', version)
                self.end_headers()
                return
            return self.reply(status, response, {'MCP-Protocol-Version': version})
        if path == '/v1/funding-history':
            payload, error = self.read_json_body()
            if error:
                return self.reply(400, {'error': error})
            return self.reply(*self.server.gateway.add_cash_flow(payload))
        if path not in ('/v1/scenario/calculate', '/v1/scenario/path'):
            return self.reply(404, {'error': '接口不存在。'})
        payload, error = self.read_json_body()
        if error:
            return self.reply(400, {'error': error})
        gateway = self.server.gateway
        if path == '/v1/scenario/calculate':
            return self.reply(*gateway.calculate_scenario(payload))
        return self.reply(*gateway.calculate_scenario_path(payload))

    def do_DELETE(self):
        if not self.local_request_allowed():
            return self.reply(403, {'error': '仅接受本机客户端请求。'})
        if urlsplit(self.path).path == '/mcp':
            return self.reply(405, {'error': 'MCP 端点不分配会话。'}, {'Allow': 'POST'})
        return self.reply(404, {'error': '接口不存在。'})

    def log_message(self, *_):
        pass
