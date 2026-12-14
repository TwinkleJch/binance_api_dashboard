import json
import threading
import unittest
from decimal import Decimal
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import Mock

from agent_mcp import PROTOCOL_VERSION
from cache import Cache, trade_row
from gateway import Gateway, Handler
from history import history_start


class MCPGatewayStub:
    def __init__(self):
        self.call = None

    def read_trades(self, symbol, period, force, *, query, bucket, request_history):
        self.call = {
            'symbol': symbol,
            'period': period,
            'force': force,
            'query': query,
            'bucket': bucket,
            'request_history': request_history,
        }
        return 200, {'data': [], 'history': {'state': 'ready'}}

    def calculate_scenario(self, payload):
        self.call = payload
        return 200, {'account': {'remainingBuffer': '9000'}}

    def read_live(self, refresh, *, wait):
        self.call = {'refresh': refresh, 'wait': wait}
        return 200, {'positions': []}

    def health(self):
        return 200, {'service': 'binance-um-gateway', 'ready': True}


class AgentMCPApiTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.gateway = MCPGatewayStub()
        self.server.gateway = self.gateway
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, message, *, headers=None, method='POST'):
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        body = json.dumps(message).encode('utf-8') if message is not None else None
        request_headers = {'Accept': 'application/json, text/event-stream', **(headers or {})}
        if body is not None:
            request_headers.setdefault('Content-Type', 'application/json')
        connection.request(method, '/mcp', body=body, headers=request_headers)
        response = connection.getresponse()
        payload = response.read()
        status = response.status
        response_headers = response.headers
        connection.close()
        return status, json.loads(payload) if payload else None, response_headers

    def test_initialize_and_list_expose_all_dashboard_tools(self):
        status, initialized, headers = self.request({
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
            'params': {'protocolVersion': PROTOCOL_VERSION, 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}},
        })

        self.assertEqual(status, 200)
        self.assertEqual(initialized['result']['protocolVersion'], PROTOCOL_VERSION)
        self.assertEqual(headers['MCP-Protocol-Version'], PROTOCOL_VERSION)

        status, listed, _ = self.request({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})

        names = {tool['name'] for tool in listed['result']['tools']}
        self.assertEqual(status, 200)
        self.assertTrue({
            'get_gateway_health', 'get_live_overview', 'get_risk_settings', 'save_risk_settings',
            'list_symbols', 'get_scenario_snapshot', 'calculate_risk_scenario',
            'calculate_risk_path', 'get_open_orders', 'get_order_history', 'query_trades',
            'get_trade_statistics', 'get_trade_review', 'wait_for_updates',
        }.issubset(names))
        self.assertFalse({'place_order', 'cancel_order'} & names)

    def test_initialize_honors_a_supported_client_protocol_version(self):
        version = '2025-06-18'
        status, response, headers = self.request({
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
            'params': {'protocolVersion': version, 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}},
        })

        self.assertEqual(status, 200)
        self.assertEqual(response['result']['protocolVersion'], version)
        self.assertEqual(headers['MCP-Protocol-Version'], version)

    def test_trade_tool_forwards_filters_and_pagination(self):
        status, response, _ = self.request({
            'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
            'params': {
                'name': 'query_trades',
                'arguments': {
                    'symbol': 'BTCUSDT', 'period': '7day', 'page': 2, 'limit': 25,
                    'side': 'BUY', 'filters': {'price': '>=25000'}, 'sync': False,
                },
            },
        })

        result = response['result']
        self.assertEqual(status, 200)
        self.assertFalse(result['isError'])
        self.assertEqual(result['structuredContent']['httpStatus'], 200)
        self.assertEqual(self.gateway.call['symbol'], 'BTCUSDT')
        self.assertEqual(self.gateway.call['period'], '7day')
        self.assertEqual(self.gateway.call['query'].page, 2)
        self.assertEqual(self.gateway.call['query'].limit, 25)
        self.assertEqual(self.gateway.call['query'].filters, {'price': '>=25000'})
        self.assertFalse(self.gateway.call['request_history'])

    def test_trade_statistics_tool_sorts_aggregates_by_exact_amount(self):
        end = 1_800_000_000_000
        start = history_start(end, 7)
        client = Mock()
        client.exchange_ms.return_value = end
        cache = Cache(':memory:')
        gateway = Gateway(client, cache)
        self.addCleanup(gateway.close)
        values = [
            ('AAAUSDT', '9'), ('BBBUSDT', '5000'), ('CCCUSDT', '9007199254740992.01'),
            ('DDDUSDT', '9007199254740991.02'), ('DDDUSDT', '1'),
        ]
        for trade_id, (symbol, amount) in enumerate(values, 1):
            cache.save_history('trade', symbol, [trade_row({
                'symbol': symbol, 'id': trade_id, 'orderId': 10, 'time': end - 1000,
                'quoteQty': amount, 'realizedPnl': amount, 'commission': '0.01',
                'commissionAsset': 'USDT',
            })], start, end, covered=True)
        self.server.gateway = gateway

        _, descending, _ = self.request({
            'jsonrpc': '2.0', 'id': 8, 'method': 'tools/call',
            'params': {'name': 'get_trade_statistics', 'arguments': {
                'bucket': 'symbol', 'sort': 'quoteQty', 'order': 'desc',
                'page': 1, 'limit': 2, 'sync': False,
            }},
        })
        page = descending['result']['structuredContent']['data']
        self.assertEqual([row['symbol'] for row in page['data']], ['DDDUSDT', 'CCCUSDT'])
        self.assertEqual(page['pagination'], {'page': 1, 'pages': 2, 'limit': 2, 'total': 4})

        _, ascending, _ = self.request({
            'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call',
            'params': {'name': 'get_trade_statistics', 'arguments': {
                'bucket': 'symbol', 'sort': 'quoteQty', 'order': 'asc',
                'sync': False,
            }},
        })
        rows = ascending['result']['structuredContent']['data']['data']
        self.assertEqual([row['symbol'] for row in rows], ['AAAUSDT', 'BBBUSDT', 'CCCUSDT', 'DDDUSDT'])

    def test_statistics_sort_options_match_the_tool_contract(self):
        _, listed, _ = self.request({'jsonrpc': '2.0', 'id': 10, 'method': 'tools/list'})
        tool = next(item for item in listed['result']['tools'] if item['name'] == 'get_trade_statistics')
        fields = tool['inputSchema']['properties']['sort']['enum']
        self.assertCountEqual(fields, ['period', 'time', 'symbol', 'count', 'quoteQty', 'realizedPnl'])
        self.assertEqual(tool['inputSchema']['properties']['sort']['default'], 'period')
        self.request({
            'jsonrpc': '2.0', 'id': 11, 'method': 'tools/call',
            'params': {'name': 'get_trade_statistics', 'arguments': {}},
        })
        query = self.gateway.call['query']
        self.assertEqual((query.sort, query.order), ('period', 'desc'))
        for field, expected in [('time', 200), ('count', 200), ('price', 400), ('commission', 400)]:
            with self.subTest(sort=field):
                _, response, _ = self.request({
                    'jsonrpc': '2.0', 'id': 11, 'method': 'tools/call',
                    'params': {'name': 'get_trade_statistics', 'arguments': {'sort': field}},
                })
                self.assertEqual(response['result']['structuredContent']['httpStatus'], expected)

    def test_scenario_tool_preserves_decimal_inputs(self):
        status, response, _ = self.request({
            'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
            'params': {
                'name': 'calculate_risk_scenario',
                'arguments': {
                    'prices': {'BTCUSDT': 25000},
                    'additions': [{'symbol': 'BTCUSDT', 'price': 25000, 'quantity': 0.005}],
                },
            },
        })

        self.assertEqual(status, 200)
        self.assertEqual(response['result']['structuredContent']['data']['account']['remainingBuffer'], '9000')
        self.assertEqual(self.gateway.call['additions'][0]['quantity'], Decimal('0.005'))

    def test_invalid_arguments_and_unknown_tools_are_reported_as_tool_errors(self):
        _, invalid, _ = self.request({
            'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call',
            'params': {'name': 'get_live_overview', 'arguments': {'refresh': 'yes'}},
        })
        _, missing, _ = self.request({
            'jsonrpc': '2.0', 'id': 6, 'method': 'tools/call',
            'params': {'name': 'place_order', 'arguments': {}},
        })

        self.assertTrue(invalid['result']['isError'])
        self.assertEqual(invalid['result']['structuredContent']['httpStatus'], 400)
        self.assertTrue(missing['result']['isError'])
        self.assertEqual(missing['result']['structuredContent']['httpStatus'], 404)

    def test_notifications_and_streaming_get_follow_stateless_transport(self):
        status, payload, _ = self.request({
            'jsonrpc': '2.0', 'method': 'notifications/initialized',
        })
        self.assertEqual(status, 202)
        self.assertIsNone(payload)

        status, _, headers = self.request(None, method='GET')
        self.assertEqual(status, 405)
        self.assertEqual(headers['Allow'], 'POST')

    def test_mcp_rejects_foreign_origins(self):
        status, _, _ = self.request(
            {'jsonrpc': '2.0', 'id': 7, 'method': 'tools/list'},
            headers={'Origin': 'http://example.com'},
        )

        self.assertEqual(status, 403)


if __name__ == '__main__':
    unittest.main()
