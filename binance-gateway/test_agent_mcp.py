import json
import threading
import unittest
from decimal import Decimal
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from agent_mcp import PROTOCOL_VERSION
from gateway import Handler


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
