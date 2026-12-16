"""维持当前持仓合约的 U 本位标记价连接。"""

import json
import threading
import time
from decimal import Decimal

import websocket

from .binance_client import BinanceError


class MarkPrices:
    def __init__(self, client, stop, publish):
        self.client = client
        self.stop = stop
        self.publish = publish
        self.changed = threading.Event()
        self.lock = threading.Lock()
        self.symbols = frozenset()
        self.prices = {}

    def track(self, symbols):
        symbols = frozenset(symbols)
        with self.lock:
            if symbols == self.symbols:
                return
            self.symbols = symbols
            self.prices = {name: tick for name, tick in self.prices.items() if name in symbols}
            self.changed.set()
        self.publish('market')

    def read(self, *, include_stale=False):
        with self.lock:
            # 估值端自行校验时效，并区分报价缺失和过期。
            if include_stale:
                return self.prices.copy()
            now = self.client.exchange_ms()
            return {symbol: tick for symbol, tick in self.prices.items() if -1_000 <= now - tick['asOf'] < 5_000}

    def run(self):
        retry = 1
        while not self.stop.is_set():
            with self.lock:
                symbols = self.symbols
                self.changed.clear()
            if not symbols:
                if not self.stop.is_set():
                    self.changed.wait()
                continue
            socket = None
            started = time.monotonic()
            try:
                socket = self.client.connect_market(symbols)
                socket.settimeout(0.2)
                self._receive(socket, symbols)
            except (BinanceError, websocket.WebSocketException, OSError, ValueError, KeyError, TypeError, ArithmeticError):
                # 丢失行情时让看板回到币安账户样本。
                with self.lock:
                    self.prices.clear()
                self.publish('market')
                retry = 1 if time.monotonic() - started >= 10 else min(retry * 2, 30)
                self.changed.wait(retry)
            finally:
                if socket is not None:
                    try:
                        socket.close(timeout=1)
                    except (websocket.WebSocketException, OSError):
                        pass

    def _receive(self, socket, symbols):
        last_tick = time.monotonic()
        due = 0
        next_publish = 0
        while not self.stop.is_set() and not self.changed.is_set():
            now = time.monotonic()
            if now - last_tick > 6:
                raise BinanceError('币安标记价流超时。')
            if due and now >= due:
                self.publish('market')
                due, next_publish = 0, now + 0.75
            try:
                raw = socket.recv()
            except websocket.WebSocketTimeoutException:
                continue
            if not raw:
                raise BinanceError('币安标记价流已断开。')
            event = json.loads(raw).get('data', {})
            symbol = event.get('s')
            if symbol not in symbols or event.get('e') != 'markPriceUpdate':
                continue
            price = Decimal(event['p'])
            stamp = int(event['E'])
            if not price.is_finite() or price <= 0 or abs(self.client.exchange_ms() - stamp) > 5_000:
                continue
            with self.lock:
                previous = self.prices.get(symbol)
                if symbol not in self.symbols or (previous and stamp <= previous['asOf']):
                    continue
                self.prices[symbol] = {'price': event['p'], 'asOf': stamp}
            last_tick = time.monotonic()
            if not due:
                # 合并相邻合约的行情，减少界面重绘。
                due = max(last_tick + 0.05, next_publish)
