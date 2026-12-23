"""协调账户采集、历史补查、风险试算和更新通知。"""

import json
import random
import threading
import time
from decimal import Decimal

import websocket

from exchange.binance_client import BinanceError, epoch_ms
from exchange.market import MarkPrices
from records.cache import intersect_ranges, missing_ranges, order_row, record_key, stream_rows
from records.history import History, KINDS, PERIODS, TRADE_SETTLE_MS, TRADE_SYMBOLS, history_start
from risk import (
    RiskSettingsStore,
    ScenarioUnavailable,
    UnsupportedMarginMode,
    build_current_scenario_snapshot,
    calculate_live_risk,
    calculate_price_path,
    calculate_scenario as calculate_scenario_payload,
)
from trades.notifications import TradeEmailNotifier
from trades.review import build_trade_review

from .updates import Updates


ACCOUNT_INTERVAL = 10
ORDERS_INTERVAL = 120
ASSET_INTERVAL = 15
SETTINGS_INTERVAL = 300
CONTRACT_INTERVAL = 3600


class Gateway:
    def __init__(self, client, cache, risk_settings=None, trade_notifier=None):
        self.client = client
        self.cache = cache
        self.risk_settings = risk_settings or RiskSettingsStore()
        self.stop = threading.Event()
        self.wake_account = threading.Event()
        self.wake_orders = threading.Event()
        self.wake_inputs = threading.Event()
        self.updates = Updates(self.stop)
        self.market = MarkPrices(client, self.stop, self.updates.publish)
        self.order_sync_lock = threading.Lock()
        self.last_order_sync = (0, 0)
        self.history = History(client, cache, self.stop, self.updates.publish)
        self.trade_notifier = trade_notifier if trade_notifier is not None else TradeEmailNotifier.from_env()
        self.lock = threading.Lock()
        self.account_sample = threading.Condition(self.lock)
        self.account_checked = 0
        self.errors = {}
        self.stream = {'state': 'connecting', 'connectedAt': None, 'lastEventAt': None, 'error': None}
        self.stream_generation = 0
        self.orders_generation = -1
        self.account_revision = 0
        self.account_calibrated = -1
        self.account_generation = -1
        self.config_revision = 0
        self.config_calibrated = -1
        self.last_order_event = 0
        self.last_trade_time = 0
        self.threads = []

    def start(self):
        if self.trade_notifier is not None:
            self.trade_notifier.start()
        positions = self.cache.snapshot('positions')
        if positions:
            self.market.track(row['symbol'] for row in positions['data'])
            self.history.remember_trade_symbols(dict.fromkeys(
                (row['symbol'] for row in positions['data']), positions['asOf']))
        self.history.request('trades', None, PERIODS['3month'])
        for task in (self._poll_clock, self._read_stream, self._poll_account, self._poll_orders, self._poll_inputs,
                     self.market.run, self.history.run):
            thread = threading.Thread(target=task, name=task.__name__, daemon=True)
            thread.start()
            self.threads.append(thread)

    def close(self):
        self.stop.set()
        self.wake_account.set()
        self.wake_orders.set()
        self.wake_inputs.set()
        self.market.changed.set()
        with self.account_sample:
            self.account_sample.notify_all()
        self.history.wake()
        self.updates.wake()
        for thread in self.threads:
            thread.join()
        if self.trade_notifier is not None:
            self.trade_notifier.close()
        self.cache.close()

    def _capture(self, name, fetch):
        delay = 0
        error = None
        try:
            fetch()
        except BinanceError as failure:
            error, delay = str(failure), failure.retry_after
        except (KeyError, TypeError, ValueError, ArithmeticError):
            error = '币安返回的字段不完整。'
        with self.lock:
            self.errors[name] = error
        return delay

    def _wait_poll(self, wake, started, interval, backoff):
        if self.stop.wait(backoff):
            return
        wake.wait(max(0, started + interval - time.monotonic()))
        # 合并短时间内到达的账户事件。
        self.stop.wait(max(0, started + 1 - time.monotonic()))

    def _poll_clock(self):
        while not self.stop.is_set():
            try:
                self.client.sync_time()
            except BinanceError as error:
                # 保留上次偏移，校时失败时遵守接口退避时间。
                self.stop.wait(max(30, error.retry_after))
            else:
                self.updates.publish('market')
                self.stop.wait(300)

    def _poll_account(self):
        while not self.stop.is_set():
            started = time.monotonic()
            self.wake_account.clear()
            backoff = self._capture('account', self._refresh_account)
            with self.account_sample:
                self.account_checked = started
                self.account_sample.notify_all()
            self.updates.publish('account')
            self._wait_poll(self.wake_account, started, 4 if self.errors['account'] else ACCOUNT_INTERVAL, backoff)

    def _refresh_account(self):
        with self.lock:
            revision, generation = self.account_revision, self.stream_generation
        risk = self.client.get('/fapi/v3/positionRisk')
        data = self.client.get('/fapi/v3/account')
        for name in ('totalMarginBalance', 'totalMaintMargin', 'totalUnrealizedProfit'):
            if not Decimal(data[name]).is_finite():
                raise ValueError(name)
        if not isinstance(risk, list) or not isinstance(data['assets'], list) or not isinstance(data['positions'], list):
            raise ValueError('account')
        rows = [row for row in risk if Decimal(row['positionAmt'])]

        def amounts(positions):
            return {(row['symbol'], row['positionSide']): Decimal(row['positionAmt'])
                    for row in positions if Decimal(row['positionAmt'])}

        if amounts(rows) != amounts(data['positions']):
            self.wake_account.set()
            raise BinanceError('持仓正在变化，等待下一次账户校准。')
        with self.cache.lock:
            self.cache.save_account(epoch_ms(), data, rows)
            with self.lock:
                self.account_calibrated, self.account_generation = revision, generation
        self.market.track(row['symbol'] for row in rows)
        self.history.remember_trade_symbols(dict.fromkeys((row['symbol'] for row in rows), self.client.exchange_ms()))

    def _poll_inputs(self):
        settings_due = contracts_due = 0
        while not self.stop.is_set():
            started = time.monotonic()
            forced = self.wake_inputs.is_set()
            self.wake_inputs.clear()
            backoff = 0
            if forced or started >= settings_due:
                backoff = self._capture('margin-settings', self._refresh_settings)
                self.updates.publish('account')
                if not backoff and not self.stop.is_set():
                    backoff = self._capture('risk-tiers', self._refresh_tiers)
                retry = self.errors.get('margin-settings') or self.errors.get('risk-tiers')
                settings_due = time.monotonic() + max(backoff, ASSET_INTERVAL if retry else SETTINGS_INTERVAL)
            if not backoff and not self.stop.is_set():
                backoff = self._capture('asset-index', self._refresh_asset_index)
            self.updates.publish('account')
            if not backoff and not self.stop.is_set() and started >= contracts_due:
                backoff = self._capture('trade-assets', self._refresh_trade_assets)
                retry = self.errors.get('trade-assets')
                contracts_due = time.monotonic() + max(backoff, 60 if retry else CONTRACT_INTERVAL)
                self.updates.publish('trades')
            self._wait_poll(self.wake_inputs, started, ASSET_INTERVAL, backoff)

    def _refresh_settings(self):
        with self.lock:
            revision = self.config_revision
        mode = self.client.get('/fapi/v1/multiAssetsMargin')['multiAssetsMargin']
        if not isinstance(mode, bool):
            raise ValueError('multiAssetsMargin')
        config = {row['symbol']: row['marginType'] for row in self.client.get('/fapi/v1/symbolConfig')}
        with self.cache.lock:
            self.cache.save_snapshot('margin-settings', epoch_ms(), {'multiAssets': mode, 'marginTypes': config})
            with self.lock:
                self.config_calibrated = revision

    def _refresh_tiers(self):
        tiers = {row['symbol']: row['brackets'] for row in self.client.get('/fapi/v1/leverageBracket')}
        self.cache.save_snapshot('risk-tiers', epoch_ms(), tiers)

    def _refresh_asset_index(self):
        rates = {row['symbol']: row for row in self.client.asset_index()}
        self.cache.save_snapshot('asset-index', epoch_ms(), rates)

    def _refresh_trade_assets(self):
        contracts = self.client.exchange_info()['symbols']
        previous = self.cache.snapshot('trade-assets')
        assets = previous['data'] if previous else {}
        current = {row['symbol']: {'quoteAsset': row['quoteAsset'], 'marginAsset': row['marginAsset']}
                   for row in contracts if row.get('quoteAsset') and row.get('marginAsset')}
        self.cache.save_snapshot('trade-assets', epoch_ms(), {**assets, **current})
        catalog = {row['symbol']: row.get('status') for row in contracts if row.get('symbol')}
        self.cache.save_snapshot('symbol-catalog', epoch_ms(), catalog)

    def _poll_orders(self):
        while not self.stop.is_set():
            started = time.monotonic()
            self.wake_orders.clear()
            backoff = self._sync_orders()
            with self.lock:
                healthy = self.stream['state'] == 'connected' and not self.errors['open-orders']
            interval = ORDERS_INTERVAL if healthy else 15
            self._wait_poll(self.wake_orders, started, interval, backoff)
    def _sync_orders(self):
        requested = time.perf_counter_ns()
        with self.order_sync_lock:
            completed, backoff = self.last_order_sync
            if completed < requested:
                backoff = self._capture('open-orders', self._refresh_orders)
                self.last_order_sync = time.perf_counter_ns(), backoff
                self.updates.publish('orders')
            return backoff

    def _refresh_orders(self):
        with self.lock:
            generation = self.stream_generation
        self.cache.begin_order_sync()
        try:
            rows = []
            for kind, endpoint in (('ordinary', '/fapi/v1/openOrders'), ('conditional', '/fapi/v1/openAlgoOrders')):
                data = self.client.get(endpoint)
                if not isinstance(data, list):
                    raise ValueError('orders')
                rows.extend(order_row(kind, row) for row in data)
            self.cache.finish_order_sync(rows, epoch_ms())
        except Exception:
            self.cache.finish_order_sync()
            raise
        self.history.remember_trade_symbols(dict.fromkeys((row['symbol'] for row in rows), self.client.exchange_ms()))
        with self.lock:
            self.orders_generation = generation

    def _read_stream(self):
        attempts = 0
        while not self.stop.is_set():
            socket = None
            retry_after = 0
            started = time.monotonic()
            try:
                listen_key = self.client.start_stream()
                socket = self.client.connect_stream(listen_key)
                socket.settimeout(4)
                with self.lock:
                    self.stream_generation += 1
                    self.config_revision += 1
                    self.stream.update(state='connected', connectedAt=epoch_ms(), error=None)
                self.wake_orders.set()
                self.wake_account.set()
                self.wake_inputs.set()
                self.history.stream_changed(True)
                self.updates.publish('account', 'orders', 'trades')
                self._receive(socket)
                message = '正在重新建立币安数据流。'
            except BinanceError as error:
                message, retry_after = str(error), error.retry_after
            except websocket.WebSocketBadStatusException as error:
                message = f'币安 WebSocket 握手失败（HTTP {error.status_code}）。'
            except (websocket.WebSocketException, OSError):
                message = '币安 WebSocket 连接中断。'
            except (ValueError, TypeError, KeyError, ArithmeticError):
                message = '币安 WebSocket 事件字段不完整，正在重新同步。'
            finally:
                if socket is not None:
                    try:
                        socket.close(timeout=1)
                    except (websocket.WebSocketException, OSError):
                        pass
            with self.lock:
                disconnected = self.stream['state'] == 'connected'
                self.stream.update(state='reconnecting', error=message)
            if disconnected:
                self.wake_orders.set()
                self.history.stream_changed(False)
            self.updates.publish('account', 'orders', 'trades')
            attempts = 0 if time.monotonic() - started >= 60 else min(attempts + 1, 6)
            if self.stop.wait(max(retry_after, min(60, 2 ** attempts) + random.random())):
                break

    def _receive(self, socket):
        connected = time.monotonic()
        renew_at = connected + 30 * 60
        reconnect_at = connected + 23 * 3600 + 50 * 60
        ping_at = connected
        pong_deadline = None
        while not self.stop.is_set():
            now = time.monotonic()
            if now >= reconnect_at:
                return
            if now >= renew_at:
                self.client.renew_stream()
                renew_at = time.monotonic() + 30 * 60
            if pong_deadline is not None and now >= pong_deadline:
                raise BinanceError('币安 WebSocket 心跳超时。')
            if pong_deadline is None and now >= ping_at:
                socket.ping(b'gateway')
                pong_deadline = now + 15

            try:
                opcode, payload = socket.recv_data(control_frame=True)
            except websocket.WebSocketTimeoutException:
                continue
            if opcode == websocket.ABNF.OPCODE_PONG and payload == b'gateway':
                pong_deadline, ping_at = None, time.monotonic() + 30
            if opcode == websocket.ABNF.OPCODE_CLOSE:
                raise BinanceError('币安关闭了用户数据流。')
            if opcode != websocket.ABNF.OPCODE_TEXT:
                continue
            event = json.loads(payload)
            event_type = event.get('e')
            if event_type == 'listenKeyExpired':
                raise BinanceError('币安 listenKey 已过期。')
            self._handle_event(event, event_type)
            with self.lock:
                self.stream['lastEventAt'] = epoch_ms()

    def _handle_event(self, event, event_type):
        if event_type in ('ACCOUNT_UPDATE', 'ACCOUNT_CONFIG_UPDATE', 'MARGIN_CALL'):
            with self.lock:
                self.account_revision += 1
                if event_type == 'ACCOUNT_CONFIG_UPDATE':
                    self.config_revision += 1
                    self.wake_inputs.set()
            self.wake_account.set()
            self.updates.publish('account')
        elif event_type in ('ORDER_TRADE_UPDATE', 'ALGO_UPDATE'):
            order, trade = stream_rows(event)
            new_trade = self.cache.apply_event(order, trade)
            if new_trade and self.trade_notifier is not None:
                self.trade_notifier.submit(trade)
            self.history.remember_trade_symbols({order['symbol']: order['updateTime']})
            with self.lock:
                self.last_order_event = epoch_ms()
                if trade is not None:
                    self.last_trade_time = max(self.last_trade_time, trade['time'])
                    self.account_revision += 1
            if trade is not None:
                self.wake_account.set()
                self.updates.publish('orders', 'trades', 'account')
            else:
                self.updates.publish('orders')

    def _freshness(self, name, stamp, interval):
        with self.lock:
            error = self.errors.get('account' if name == 'positions' else name)
            stream_stale = name == 'open-orders' and (
                self.stream['state'] != 'connected' or self.stream_generation != self.orders_generation)
        stale = stamp is None or bool(error) or stream_stale or epoch_ms() - stamp > (interval * 2 + 5) * 1000
        return {'asOf': stamp, 'stale': stale, 'error': error}

    def read_snapshot(self, name):
        snapshot = self.cache.snapshot(name)
        meta = self._freshness(name, snapshot['asOf'] if snapshot else None, ACCOUNT_INTERVAL)
        return (200, {**snapshot, **meta}) if snapshot else (503, meta)

    def _read_live_inputs(self, force=False, *, wait=False):
        refreshed = True
        if force:
            asked = time.monotonic()
            self.wake_account.set()
            if wait:
                with self.account_sample:
                    refreshed = self.account_sample.wait_for(
                        lambda: self.stop.is_set() or self.account_checked >= asked, timeout=4)
        names = ('account', 'positions', 'margin-settings', 'risk-tiers', 'asset-index')
        with self.cache.lock:
            account, positions, settings, tiers, rates = (self.cache.snapshot(name) for name in names)
            stamp = account['asOf'] if account else None
            meta = self._freshness('account', stamp, ACCOUNT_INTERVAL)
            if account is None or positions is None or settings is None:
                return 503, {**meta, 'error': meta['error'] or '网关正在读取账户和保证金配置。'}
            with self.lock:
                private_ok = self.stream['state'] == 'connected'
                awaiting = (self.account_revision != self.account_calibrated or
                            self.account_generation != self.stream_generation)
                settings_pending = self.config_revision != self.config_calibrated
                settings_ok = not settings_pending and not self.errors.get('margin-settings')
                tier_error = self.errors.get('risk-tiers')
                rate_error = self.errors.get('asset-index')
        now = epoch_ms()
        symbols = {row['symbol'] for row in positions['data']}
        assets = {row['marginAsset'] + 'USD' for row in positions['data'] if row.get('marginAsset')}
        config = settings['data']
        reference = {
            'tiers': {symbol: tiers['data'][symbol] for symbol in symbols if tiers and symbol in tiers['data']},
            'rates': {asset: rates['data'][asset] for asset in assets if rates and asset in rates['data']},
        }
        tier_status = reference_status(tiers, now, 2 * SETTINGS_INTERVAL * 1000, tier_error)
        rate_status = reference_status(rates, now, 45_000, rate_error)
        if not symbols:
            tier_status['stale'] = rate_status['stale'] = False
        elif tiers is not None and symbols - reference['tiers'].keys():
            tier_status['stale'] = True
            tier_status['error'] = tier_status['error'] or '部分持仓的维持保证金档位缺失。'
        if rates is not None and assets - reference['rates'].keys():
            rate_status['stale'] = True
            rate_status['error'] = rate_status['error'] or '部分持仓的美元折算价缺失。'
        reference['status'] = {'tiers': tier_status, 'rates': rate_status}
        market_ready = bool(private_ok and not awaiting and settings_ok and not meta['stale'] and
                            not tier_status['stale'] and not rate_status['stale'])
        market_until = None
        if market_ready:
            deadlines = [stamp + (2 * ACCOUNT_INTERVAL + 5) * 1000]
            if symbols:
                deadlines.extend((rate_status['validUntil'], tier_status['validUntil']))
            market_until = min(deadlines)
        reconciling = not refreshed or (private_ok and (awaiting or not settings_ok))
        risk_settings = self.risk_settings.read()
        payload = {
            **meta,
            'account': account['data'],
            'positions': positions['data'],
            'multiAssets': config['multiAssets'],
            'marginTypes': {symbol: config['marginTypes'].get(symbol) for symbol in symbols},
            'reference': reference,
            'marketReady': market_ready,
            'marketUntil': market_until,
            'exchangeOffsetMs': self.client.offset_ms,
            'reconciling': reconciling,
            'privateConnected': private_ok,
            'riskSettings': risk_settings,
        }
        return 200, payload

    def read_live(self, force=False, *, wait=False):
        status, payload = self._read_live_inputs(force, wait=wait)
        if status == 200:
            payload['liveRisk'] = calculate_live_risk(
                payload, payload['riskSettings'], self.market.read(include_stale=True), epoch_ms(),
            )
        return status, payload

    def read_updates(self, cursor):
        payload = self.updates.read(cursor)
        if any(channel in payload['changed'] for channel in ('account', 'market', 'settings')):
            status, data = self.read_live()
            payload['live'] = {'status': status, 'data': data}
        if 'market' in payload['changed']:
            payload['quotes'] = self.market.read()
        if 'settings' in payload['changed']:
            payload['riskSettings'] = self.risk_settings.read()
        return 200, payload

    def read_settings(self):
        return 200, self.risk_settings.read()

    def write_settings(self, payload, *, if_unsaved=False):
        try:
            settings = self.risk_settings.update(payload, epoch_ms(), if_unsaved=if_unsaved)
        except ValueError as error:
            return 400, {'error': str(error)}
        except OSError:
            return 503, {'error': '本机风险设置无法写入。'}
        self.updates.publish('settings')
        return 200, settings

    def add_cash_flow(self, payload):
        try:
            settings = self.risk_settings.add_cash_flow(payload, epoch_ms())
        except ValueError as error:
            return 400, {'error': str(error)}
        except OSError:
            return 503, {'error': '本机出入金记录无法写入。'}
        self.updates.publish('settings')
        return 200, settings

    def read_scenario(self, force=False, *, wait=False):
        status, live = self._read_live_inputs(force, wait=wait)
        if status != 200:
            return status, live
        try:
            return 200, build_current_scenario_snapshot(
                live, live['riskSettings'], self.market.read(include_stale=True), epoch_ms(),
            )
        except UnsupportedMarginMode as error:
            return 409, {'error': str(error), 'asOf': live.get('asOf'),
                         'multiAssets': live.get('multiAssets'), 'marginTypes': live.get('marginTypes')}
        except (ValueError, KeyError, TypeError, ArithmeticError) as error:
            reason = str(error) if isinstance(error, ScenarioUnavailable) else '网关风险输入尚未就绪。'
            return 503, {'error': reason, 'asOf': live['asOf'],
                         'marketReady': live['marketReady'], 'reconciling': live['reconciling'],
                         'referenceStatus': live['reference']['status']}

    def _calculate_risk(self, evaluate, payload):
        status, snapshot = self.read_scenario()
        if status != 200:
            return status, snapshot
        try:
            return 200, evaluate(snapshot, payload)
        except (ValueError, KeyError, TypeError, ArithmeticError) as error:
            return 400, {'error': str(error)}

    def calculate_scenario(self, payload):
        return self._calculate_risk(calculate_scenario_payload, payload)

    def calculate_scenario_path(self, payload):
        return self._calculate_risk(calculate_price_path, payload)

    def read_trade_review(self, symbol, period, force=False, *, request_history=True):
        if symbol is None:
            return 400, {'error': '成交复盘需要指定 symbol。'}
        live_status, live = self._read_live_inputs()
        status, trades = self.read_trades(
            symbol, period, force, request_history=request_history,
        )
        if status != 200:
            return status, trades

        positions = live['positions'] if live_status == 200 else []
        position_stale = bool(
            live_status != 200 or live.get('stale') or live.get('reconciling') or not live.get('privateConnected')
        )
        history = trades['history']
        gaps = history['missingRanges']
        with self.lock:
            connected_at = self.stream.get('connectedAt') if self.stream['state'] == 'connected' else None
        # 最近尚未由 REST 核对的区间需要连续的私有流补足。
        tail_covered = connected_at is not None and connected_at <= history['checkedThrough'] + 1
        history_complete = (history['state'] not in ('error', 'partial') and tail_covered and
                            all(first >= connected_at for first, _ in gaps))
        review = build_trade_review(
            trades, symbol, positions, live['asOf'] if live_status == 200 else None,
            position_stale, history_complete,
        )
        review['positionError'] = live.get('error') if live_status != 200 else None
        review['source'] = 'gateway'
        review['streamConnected'] = trades.get('streamConnected')
        review['streamError'] = trades.get('streamError')
        review['historyStatus'] = history.get('state')
        review['historyError'] = history.get('error')
        review['missingRanges'] = gaps
        review['coveredRanges'] = history.get('coveredRanges')
        review['symbols'] = trades.get('symbols', [])
        review['positions'] = [
            {'symbol': row['symbol'], 'qty': row['positionAmt']}
            for row in positions
        ]
        review['reviewVersion'] = 1
        return 200, review

    def read_open_orders(self, symbol, force=False):
        if force:
            self._sync_orders()
        stamp, rows = self.cache.read_open_orders(symbol)
        meta = self._freshness('open-orders', stamp, ORDERS_INTERVAL)
        with self.lock:
            last_event = self.last_order_event
        if stamp is not None and last_event > stamp:
            meta['asOf'] = last_event
        return (200 if stamp is not None else 503), {**meta, 'data': rows}

    def read_symbols(self):
        catalog = self.cache.snapshot('symbol-catalog')
        positions = self.cache.snapshot('positions')
        _, orders = self.cache.read_open_orders(None)
        active = {
            row['symbol']
            for row in (positions['data'] if positions else [])
            if row.get('symbol') and Decimal(str(row.get('positionAmt', '0'))) != 0
        }
        active.update(row['symbol'] for row in orders if row.get('symbol'))
        listed = {
            symbol for symbol, status in (catalog['data'] if catalog else {}).items()
            if status == 'TRADING'
        }
        listed.update(active)
        stamp = catalog['asOf'] if catalog else None
        stale = stamp is None or epoch_ms() - stamp > CONTRACT_INTERVAL * 1000
        return 200, {
            'asOf': stamp,
            'stale': stale,
            'pending': catalog is None,
            'error': '当前合约目录尚未就绪。' if catalog is None else None,
            'symbols': [
                {'symbol': symbol, 'active': symbol in active}
                for symbol in sorted(listed, key=lambda name: (name not in active, name))
            ],
        }

    def read_history(self, group, symbol, period, force=False):
        if group == 'trades':
            return self.read_trades(symbol, period, force)
        days = PERIODS[period]
        job = {'state': 'cached', 'error': None}
        if symbol is not None:
            job = self.history.request(group, symbol, days, force=force)
        end = self.client.exchange_ms()
        start = history_start(end, days)
        kinds = KINDS[group]
        payload = {'symbol': symbol, 'period': period, 'from': start, 'to': end}
        with self.cache.lock:
            rows = self.cache.read_records(kinds, symbol, start, end)
            coverage = ({kind: self.cache.ranges(kind, symbol, start, end) for kind in kinds}
                        if symbol is not None else {})
            current = self.cache.open_orders
            rows = [{**row, 'current': record_key(row) in current} for row in rows]
        return 200, {**payload, 'history': {'state': job['state'], 'error': job['error'], 'coveredRanges': coverage},
                     'data': rows}

    def read_trades(self, symbol, period, force=False, *, query=None, bucket=None, request_history=True):
        days = PERIODS[period]
        now = self.client.exchange_ms()
        with self.lock:
            end = max(now, self.last_trade_time)
            stream_connected = self.stream['state'] == 'connected'
            stream_error = self.stream['error']
        start, settled_end = history_start(now, days), now - TRADE_SETTLE_MS
        with self.cache.trade_report(start, end) as report:
            activity = report.activity()
            latest = max((stamp for name, _, stamp in activity if symbol is None or name == symbol), default=None)
            if symbol is None:
                discovered = sorted({name for name, _, _ in activity} | self.history.known_trade_symbols(start, report))
                discovery = report.ranges(TRADE_SYMBOLS, None, start, settled_end)
                checked = report.shared_ranges('trade', discovered, start, settled_end) if discovered else discovery
                ranges = intersect_ranges(discovery, checked)
            else:
                discovered = [symbol]
                ranges = report.ranges('trade', symbol, start, settled_end)
            gaps = list(missing_ranges(ranges, start, settled_end))
            if request_history or force:
                if symbol is None:
                    job = self.history.request_trade_symbols(discovered, days, force=force)
                else:
                    job = self.history.request('trades', symbol, days, force=force)
            else:
                job = self.history.trade_status(symbol, discovered, uncovered=bool(gaps))

            pagination = None
            if bucket:
                rows, pagination = report.statistics(symbol, query, bucket)
                snapshot = report.snapshot('trade-assets')
                assets = snapshot['data'] if snapshot else {}
                for row in rows:
                    row.update(assets.get(row['symbol'], {'quoteAsset': None, 'marginAsset': None}))
            elif query:
                rows, pagination = report.read_trade_page(start, end, symbol, query)
            else:
                rows = report.read_records(('trade',), symbol, start, end)
        result = {'symbol': symbol, 'period': period, 'from': start, 'to': end, 'latestTradeAt': latest,
                  'symbols': [{'symbol': name, 'count': count} for name, count, _ in activity],
                  'streamConnected': stream_connected, 'streamError': stream_error,
                  'history': {'state': job['state'], 'error': job['error'], 'coveredRanges': {'trade': ranges}, 'missingRanges': gaps,
                              'checkedThrough': settled_end, 'symbolCount': len(discovered)}, 'data': rows}
        if pagination is not None:
            result['pagination'] = pagination
        return 200, result

    def health(self):
        snapshots = {}
        for name, interval in (('account', ACCOUNT_INTERVAL), ('positions', ACCOUNT_INTERVAL),
                               ('open-orders', ORDERS_INTERVAL)):
            snapshot = self.cache.snapshot(name)
            snapshots[name] = self._freshness(name, snapshot['asOf'] if snapshot else None, interval)
        with self.lock:
            stream = self.stream.copy()
        return 200, {'service': 'binance-um-gateway', 'ready': all(not item['stale'] for item in snapshots.values()),
                     'stream': stream, 'snapshots': snapshots,
                     'market': {name: row['asOf'] for name, row in self.market.read().items()}}


def reference_status(snapshot, now, lifetime, error):
    as_of = snapshot['asOf'] if snapshot is not None else None
    valid_until = as_of + lifetime if as_of is not None else None
    return {'asOf': as_of, 'validUntil': valid_until, 'stale': bool(error or not valid_until or now > valid_until),
            'error': error}
