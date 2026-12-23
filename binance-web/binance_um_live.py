"""在本机提供币安 U 本位全仓实时看板。"""

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from dashboard import HOST, PORT
from dashboard.feed import AccountFeed
from dashboard.gateway_records import GatewayRecords
from dashboard.records import RECORD_PERIODS

__all__ = ['AccountFeed', 'DashboardHandler', 'GatewayRecords', 'main']


STATIC_DIR = Path(__file__).resolve().parent / 'static'
PAGE = STATIC_DIR / 'binance-um-scenario.html'
RISK_FORMAT = STATIC_DIR / 'risk-format.js'
ICON = STATIC_DIR / 'binance-um-icon.png'
TRADE_QUERY_KEYS = ('page', 'limit', 'side', 'sort', 'order', 'sync',
                    'filter.symbol', 'filter.time', 'filter.price', 'filter.quoteQty',
                    'filter.qty', 'filter.realizedPnl', 'filter.commission', 'filter.orderId')
SYMBOL_RE = re.compile(r'^[A-Z0-9_]{1,30}$')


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

    def do_POST(self):
        path = urlsplit(self.path).path
        if path != '/api/funding-history':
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
                              '{"error":"请求体不是有效的出入金记录。"}'.encode('utf-8'))
        if not isinstance(payload, dict):
            return self.reply(400, 'application/json; charset=utf-8',
                              '{"error":"出入金记录必须是 JSON 对象。"}'.encode('utf-8'))
        result = self.server.feed.gateway.add_cash_flow(payload)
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
