"""读取本机网关并兼容旧版本响应。"""

import json
from decimal import InvalidOperation
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlencode

from binance_um_snapshot import cross_account_sample, scenario_sample

from . import GATEWAY_PORT, HOST
from .records import ORDER_LABELS, normalize_trade, open_orders_payload, public_gateway_order, time_text


class GatewayRecords:
    def __init__(self):
        self.seen = False

    def _get(self, endpoint, *, timeout=1.5, **params):
        path = endpoint + ('?' + urlencode(params) if params else '')
        connection = HTTPConnection(HOST, GATEWAY_PORT, timeout=timeout)
        try:
            connection.request('GET', path)
            response = connection.getresponse()
            payload = json.load(response)
            if not isinstance(payload, dict):
                raise ValueError('gateway response')
            self.seen = True
            if response.status in (400, 404, 409, 503):
                return response.status, payload
            if response.status != 200:
                return 503, {'error': payload.get('error') or '本机网关正在准备数据。'}
            return 200, payload
        except ConnectionRefusedError:
            if not self.seen:
                return None
            return 503, {'error': '本机网关已断开。'}
        except (OSError, HTTPException, ValueError):
            return 503, {'error': '本机网关暂时无法读取。'}
        finally:
            connection.close()

    def _put(self, endpoint, payload, *, timeout=1.5):
        connection = HTTPConnection(HOST, GATEWAY_PORT, timeout=timeout)
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        try:
            connection.request(
                'PUT', endpoint, body=body,
                headers={'Content-Type': 'application/json; charset=utf-8'},
            )
            response = connection.getresponse()
            result = json.load(response)
            if not isinstance(result, dict):
                raise ValueError('gateway response')
            self.seen = True
            if response.status in (200, 400):
                return response.status, result
            return 503, {'error': result.get('error') or '本机网关暂时无法保存设置。'}
        except ConnectionRefusedError:
            if not self.seen:
                return None
            return 503, {'error': '本机网关已断开。'}
        except (OSError, HTTPException, ValueError):
            return 503, {'error': '本机网关暂时无法保存设置。'}
        finally:
            connection.close()

    def _post(self, endpoint, payload, *, timeout=1.5):
        connection = HTTPConnection(HOST, GATEWAY_PORT, timeout=timeout)
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        try:
            connection.request(
                'POST', endpoint, body=body,
                headers={'Content-Type': 'application/json; charset=utf-8'},
            )
            response = connection.getresponse()
            result = json.load(response)
            if not isinstance(result, dict):
                raise ValueError('gateway response')
            self.seen = True
            if response.status in (200, 400):
                return response.status, result
            return 503, {'error': result.get('error') or '本机出入金记录暂时无法保存。'}
        except ConnectionRefusedError:
            if not self.seen:
                return None
            return 503, {'error': '本机网关已断开。'}
        except (OSError, HTTPException, ValueError):
            return 503, {'error': '本机网关暂时无法保存出入金记录。'}
        finally:
            connection.close()

    def read_symbols(self):
        result = self._get('/v1/symbols')
        if result is not None and result[0] == 404:
            return None
        return result

    def _live_payload(self, raw):
        try:
            data, balances = cross_account_sample(raw['account'], raw['positions'], raw['marginTypes'],
                                                  raw['multiAssets'], time_text(raw['asOf']))
        except ValueError as error:
            return 503, {'error': str(error)}
        except (KeyError, TypeError, InvalidOperation):
            return 503, {'error': '币安账户样本不完整，正在等待校准。'}
        reference = raw['reference']
        live_risk = raw.get('liveRisk')
        valuation = None
        if live_risk is None:
            try:
                valuation = scenario_sample(data, balances, reference['tiers'], reference['rates'])
            except (KeyError, TypeError, InvalidOperation):
                pass
        inputs = reference.get('status')
        if inputs is None and data['positions']:
            inputs = {key: {'asOf': None, 'validUntil': None, 'stale': True, 'error': None}
                      for key in ('rates', 'tiers')}
        return 200, {**data, 'asOfMs': raw['asOf'], 'source': 'gateway', 'valuation': valuation,
                     'marketReady': raw['marketReady'] and (live_risk is not None or valuation is not None),
                     'marketUntil': raw['marketUntil'],
                     'referenceStatus': inputs or {},
                     'stale': raw['stale'], 'error': raw['error'], 'reconciling': raw['reconciling'],
                     'privateConnected': raw['privateConnected'], 'liveRisk': live_risk}

    def read_live(self, scenario=False, force=False):
        options = {'refresh': 1, 'wait': 1, 'timeout': 5} if force else {}
        if scenario:
            result = self._get('/v1/scenario', **options)
            if result is None or result[0] != 404:
                return result
        result = self._get('/v1/live', **options)
        if result is None or result[0] != 200:
            return result
        status, data = self._live_payload(result[1])
        if not scenario or status != 200:
            return status, data
        if data['valuation'] is None:
            return 503, {'error': '网关正在读取折算价或维持保证金档位。', 'refreshAfterMs': 1500,
                         'referenceStatus': data['referenceStatus']}
        account_stale = data['stale'] or data['reconciling'] or not data['privateConnected']
        return 200, {**data['valuation'], 'referenceStatus': data['referenceStatus'], 'accountStale': account_stale,
                     'stale': account_stale or any(item['stale'] for item in data['referenceStatus'].values()),
                     'error': data['error'], 'source': 'gateway'}

    def read_settings(self):
        return self._get('/v1/settings')

    def add_cash_flow(self, payload):
        return self._post('/v1/funding-history', payload)

    def write_settings(self, payload, *, if_unsaved=False):
        endpoint = '/v1/settings?if_unsaved=1' if if_unsaved else '/v1/settings'
        return self._put(endpoint, payload)

    def read_updates(self, cursor):
        result = self._get('/v1/updates', timeout=22, cursor=cursor)
        if result is None:
            return 503, {'error': '本机网关尚未启动。'}
        status, payload = result
        if status == 200 and 'live' in payload:
            raw = payload['live']
            if raw['status'] == 200:
                live_status, data = self._live_payload(raw['data'])
            else:
                live_status, data = raw['status'], raw['data']
            payload['live'] = {'ok': live_status == 200, 'data': data}
        return status, payload

    def read_open_orders(self, force=False):
        options = {'refresh': 1, 'timeout': 25} if force else {}
        result = self._get('/v1/open-orders', **options)
        if result is None or result[0] != 200:
            return result
        _, data = result
        return 200, open_orders_payload([public_gateway_order(row) for row in data['data']],
                                        time_text(data['asOf']), 'gateway',
                                        stale=data['stale'], error=data.get('error'))

    def read_review(self, symbol, period, force=False, *, sync=True):
        if symbol is None:
            return None
        params = {'symbol': symbol, 'period': period, 'sync': '1' if sync else '0'}
        if force:
            params['refresh'] = 1
        result = self._get('/v1/review', **params)
        if result is None or result[0] == 404:
            return None
        if result[0] != 200:
            return result
        _, review = result
        history = review.get('history') or {}
        ranges = (review.get('coveredRanges') or {}).get('trade', [])
        status = review.get('historyStatus') or history.get('state')
        return 200, {
            **review,
            'source': 'gateway',
            'fromMs': review.get('from'),
            'toMs': review.get('to'),
            'latestTradeAt': review.get('asOf'),
            'history': status,
            'historyDetails': history,
            'error': history.get('error') or review.get('streamError'),
            'pending': status in ('queued', 'loading'),
            'stale': status == 'error' or review.get('streamConnected') is False,
            'truncated': status == 'partial',
            'coveredRanges': ranges,
            'missingRanges': review.get('missingRanges', []),
            'checkedThrough': history.get('checkedThrough'),
            'symbolCount': history.get('symbolCount'),
        }

    def read_history(self, kind, symbol, period, force=False):
        if kind == 'trades':
            return self.read_trades(symbol, period, force, options={})
        params = {'period': period}
        if symbol is not None:
            params['symbol'] = symbol
        if force:
            params['refresh'] = 1
        result = self._get('/v1/' + kind, **params)
        if result is None or result[0] != 200:
            return result
        _, data = result
        history = data['history']
        rows = data['data']
        covered = min((max((last for _, last in ranges), default=0)
                       for ranges in history['coveredRanges'].values()), default=0)
        payload = {
            'symbol': symbol, 'period': period, 'source': 'gateway',
            'from': time_text(data['from']), 'to': time_text(data['to']),
            'asOf': time_text(covered) if covered else None,
            'history': history['state'], 'error': history.get('error'),
            'pending': history['state'] in ('queued', 'loading'),
            'stale': history['state'] == 'error', 'truncated': history['state'] == 'partial',
        }
        params = {'symbol': symbol} if symbol is not None else {}
        _, open_orders = self._get('/v1/open-orders', **params) or (503, {})
        current = open_orders.get('data')
        if current is None:
            current = [row for row in rows if row.get('current')]
        payload['asOf'] = payload['asOf'] or time_text(open_orders.get('asOf'))
        payload['stale'] = payload['stale'] or open_orders.get('stale', 'data' not in open_orders)
        payload['error'] = payload['error'] or open_orders.get('error')
        for group in ORDER_LABELS:
            open_rows = [row for row in current if row['kind'] == group]
            open_keys = {(row['symbol'], row['id']) for row in open_rows}
            past_rows = [row for row in rows if row['kind'] == group
                         and (row['symbol'], row['id']) not in open_keys]
            for suffix, records in (('Open', open_rows), ('History', past_rows)):
                payload[group + suffix] = [public_gateway_order(row) for row in records]
        payload['count'] = sum(len(payload[group + suffix]) for group in ('ordinary', 'conditional')
                               for suffix in ('Open', 'History'))
        return 200, payload

    def trade_stream_since(self):
        status, payload = self._get('/health') or (503, {})
        stream = payload.get('stream', {})
        if status == 200 and stream.get('state') == 'connected':
            return stream.get('connectedAt')
        return None

    def read_trades(self, symbol, period, force, options, *, statistics=False):
        params = {**options, 'period': period}
        if symbol is not None:
            params['symbol'] = symbol
        if force:
            params['refresh'] = 1
        endpoint = '/v1/trade-stats' if statistics else '/v1/trades'
        result = self._get(endpoint, **params)
        if result is None or result[0] != 200:
            return result
        _, data = result
        history = data['history']
        coverage = history['coveredRanges']['trade']
        connected = data.get('streamConnected')
        payload = {
            'symbol': symbol, 'period': period, 'source': 'gateway',
            'from': time_text(data['from']), 'to': time_text(data['to']), 'toMs': data['to'],
            'asOf': time_text(data.get('latestTradeAt')), 'latestTradeAt': time_text(data.get('latestTradeAt')),
            'coveredRanges': [[time_text(first), time_text(last)] for first, last in coverage],
            'missingRanges': [[time_text(first), time_text(last)] for first, last in history.get('missingRanges', [])],
            'missingRangesMs': history.get('missingRanges'),
            'checkedThrough': time_text(history.get('checkedThrough')), 'symbolCount': history.get('symbolCount'),
            'history': history['state'], 'error': history.get('error') or (data.get('streamError') if not connected else None),
            'pending': history['state'] in ('queued', 'loading'), 'streamConnected': connected,
            'stale': history['state'] == 'error' or connected is False, 'truncated': history['state'] == 'partial',
            'symbols': data.get('symbols', []),
        }
        rows = data['data'] if statistics else [normalize_trade(row) for row in data['data']]
        if 'pagination' in data:
            payload['pagination'] = data['pagination']
        return 200, {**payload, 'groups' if statistics else 'trades': rows, 'count': len(rows)}
