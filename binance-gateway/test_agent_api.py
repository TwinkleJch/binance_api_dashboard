import json
import threading
import unittest
from decimal import Decimal
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from gateway import Handler


class ReviewGatewayStub:
    def __init__(self):
        self.request = None

    def read_settings(self):
        return 200, {'initialBuffer': '10000.00', 'fundingBuffer': '2500.00', 'saved': True}

    def write_settings(self, payload, *, if_unsaved=False):
        self.request = (payload, if_unsaved)
        return 200, {'initialBuffer': '10000.00', 'fundingBuffer': '2500.00', 'saved': True}

    def read_scenario(self, force=False, *, wait=False):
        self.request = {'force': force, 'wait': wait}
        return 200, {'schema': 'binance-um-scenario/1'}

    def calculate_scenario(self, payload):
        self.request = payload
        return 200, {'account': {'remainingBuffer': '9000'}}

    def calculate_scenario_path(self, payload):
        self.request = payload
        return 200, {'firstFundingLineStep': 2}

    def read_symbols(self):
        return 200, {'symbols': [{'symbol': 'BTCUSDT', 'active': True}]}

    def read_trade_review(self, symbol, period, force, *, request_history):
        self.request = {
            'symbol': symbol,
            'period': period,
            'force': force,
            'request_history': request_history,
        }
        return 200, {'symbol': symbol, 'period': period, 'positionAvailable': True}

    def read_trades(self, symbol, period, force, *, query, bucket, request_history):
        self.request = {
            'symbol': symbol,
            'period': period,
            'force': force,
            'query': query,
            'bucket': bucket,
            'request_history': request_history,
        }
        return 200, {'data': []}


class AgentApiRouteTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.gateway = ReviewGatewayStub()
        self.server.gateway = self.gateway
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_review_route_uses_requested_period_and_cached_mode(self):
        url = (
            f'http://127.0.0.1:{self.server.server_port}'
            '/v1/review?symbol=BTCUSDT&period=7day&sync=0'
        )
        with urlopen(url) as response:
            payload = json.load(response)

        self.assertEqual(payload['period'], '7day')
        self.assertEqual(self.gateway.request, {
            'symbol': 'BTCUSDT',
            'period': '7day',
            'force': False,
            'request_history': False,
        })

    def test_symbols_route_returns_gateway_catalog(self):
        url = f'http://127.0.0.1:{self.server.server_port}/v1/symbols'
        with urlopen(url) as response:
            payload = json.load(response)

        self.assertEqual(payload['symbols'], [{'symbol': 'BTCUSDT', 'active': True}])

    def test_settings_put_persists_through_gateway_api(self):
        url = f'http://127.0.0.1:{self.server.server_port}/v1/settings?if_unsaved=1'
        body = b'{"initialBuffer":10000.00,"fundingBuffer":2500.00}'
        request = Request(url, data=body, method='PUT', headers={'Content-Type': 'application/json'})
        with urlopen(request) as response:
            payload = json.load(response)

        self.assertTrue(payload['saved'])
        self.assertEqual(self.gateway.request, ({
            'initialBuffer': Decimal('10000.00'),
            'fundingBuffer': Decimal('2500.00'),
        }, True))

    def test_scenario_calculation_routes_accept_agent_payloads(self):
        base = f'http://127.0.0.1:{self.server.server_port}'
        calculate = Request(
            base + '/v1/scenario/calculate',
            data=b'{"prices":{"BTCUSDT":25000},"additions":[{"symbol":"BTCUSDT","price":30000,"quantity":0.005}]}',
            method='POST',
            headers={'Content-Type': 'application/json'},
        )
        with urlopen(calculate) as response:
            payload = json.load(response)
        self.assertEqual(payload['account']['remainingBuffer'], '9000')
        self.assertEqual(self.gateway.request['additions'][0]['quantity'], Decimal('0.005'))

        path = Request(
            base + '/v1/scenario/path',
            data=b'{"steps":[{"prices":{"BTCUSDT":25000}}]}',
            method='POST',
            headers={'Content-Type': 'application/json'},
        )
        with urlopen(path) as response:
            payload = json.load(response)
        self.assertEqual(payload['firstFundingLineStep'], 2)

    def test_trade_statistics_route_parses_aggregate_sort_fields(self):
        base = f'http://127.0.0.1:{self.server.server_port}/v1'
        with urlopen(base + '/trade-stats'):
            query = self.gateway.request['query']
            self.assertEqual((query.sort, query.order), ('period', 'desc'))

        url = base + '/trade-stats?bucket=symbol&sort=quoteQty&order=asc&sync=0'
        with urlopen(url) as response:
            payload = json.load(response)

        self.assertEqual(payload['data'], [])
        self.assertEqual(self.gateway.request['query'].sort, 'quoteQty')
        self.assertEqual(self.gateway.request['query'].order, 'asc')
        self.assertEqual(self.gateway.request['bucket'], 'symbol')
        self.assertFalse(self.gateway.request['request_history'])

        for path in ('/trade-stats?bucket=symbol&sort=price', '/trades?sort=count'):
            with self.subTest(path=path):
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + path)
                self.assertEqual(error.exception.code, 400)
                error.exception.close()
