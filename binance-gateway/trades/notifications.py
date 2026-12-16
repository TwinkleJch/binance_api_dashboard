"""发送新观察到的合约成交提醒邮件。"""

from email.message import EmailMessage
import logging
import os
import queue
import smtplib
import ssl
import threading
from datetime import datetime, timezone, timedelta
from decimal import Decimal

from dashboard_config import ConfigError, decode_value, read_settings


LOGGER = logging.getLogger(__name__)
BEIJING = timezone(timedelta(hours=8))


class TradeEmailNotifier:
    def __init__(self, host, port, username, password, recipients, *, timeout=10):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.recipients = tuple(recipients)
        self.timeout = timeout
        self.pending = queue.Queue()
        self.stop = threading.Event()
        self.thread = None

    @classmethod
    def from_env(cls):
        user_key = 'BINANCE_TRADE_EMAIL_USER'
        password_key = 'BINANCE_TRADE_EMAIL_PASSWORD'
        settings = read_settings('BINANCE_TRADE_EMAIL_')
        if user_key in os.environ or password_key in os.environ:
            source = os.environ
        else:
            source = settings
        username = source.get(user_key, '').strip()
        password = source.get(password_key, '').strip()
        if not username and not password:
            return None
        if not username or not password:
            raise ConfigError('请在同一来源中同时填写发件邮箱和授权码。')

        def option(name, default):
            return os.getenv(name, settings.get(name, default))

        addresses = option('BINANCE_TRADE_EMAIL_TO', '')
        recipients = tuple(address.strip() for address in addresses.split(',') if address.strip())
        if not recipients:
            return None
        try:
            port = int(option('BINANCE_TRADE_EMAIL_PORT', '465'))
        except ValueError:
            raise ConfigError('BINANCE_TRADE_EMAIL_PORT 必须是有效端口。') from None
        host = option('BINANCE_TRADE_EMAIL_HOST', 'smtp.126.com').strip()
        return cls(host, port or 465, username, decode_value(password), recipients)

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._send_pending, name='trade-email', daemon=True)
            self.thread.start()

    def submit(self, trade):
        if self.thread is not None and not self.stop.is_set():
            self.pending.put(dict(trade))

    def close(self):
        if self.thread is None:
            return
        self.stop.set()
        self.pending.put(None)
        self.thread.join()

    def _send_pending(self):
        while True:
            trade = self.pending.get()
            if trade is None:
                return
            try:
                self.send(trade)
            except (OSError, smtplib.SMTPException, ValueError) as error:
                LOGGER.error('成交邮件发送失败: %s', error)

    def send(self, trade):
        message = EmailMessage()
        message['From'] = self.username
        message['To'] = ', '.join(self.recipients)
        message['Subject'] = self._subject(trade)
        message.set_content(self._body(trade))
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=context) as server:
            server.login(self.username, self.password)
            server.send_message(message)

    @staticmethod
    def _subject(trade):
        stamp = datetime.fromtimestamp(int(trade['time']) / 1000, tz=timezone.utc).astimezone(BEIJING)
        symbol = trade['symbol']
        quote_asset = next((asset for asset in ('USDT', 'USDC') if symbol.endswith(asset)), '')
        base_asset = symbol[:-len(quote_asset)] if quote_asset else symbol
        direction = {'BUY': '买入', 'SELL': '卖出'}.get(trade['side'], trade['side'])
        quantity = format(Decimal(str(trade['qty'])).normalize(), 'f')
        price = format(Decimal(str(trade['price'])).normalize(), 'f')
        return f'【bn】{stamp:%Y-%m-%d-%H:%M} {base_asset} {direction} {quantity}@{price}'

    @staticmethod
    def _body(trade):
        stamp = datetime.fromtimestamp(int(trade['time']) / 1000, tz=timezone.utc).astimezone(BEIJING)
        quantity = Decimal(str(trade['qty']))
        price = Decimal(str(trade['price']))
        quote_quantity = Decimal(str(trade.get('quoteQty') or quantity * price))
        return '\n'.join((
            '币安 U 本位合约新成交',
            f"合约: {trade['symbol']}",
            f"方向: {trade['side']} / {trade.get('positionSide') or 'BOTH'}",
            f'成交数量: {quantity}',
            f'成交价格: {price}',
            f'成交额: {quote_quantity}',
            f"手续费: {trade.get('commission') or '0'} {trade.get('commissionAsset') or ''}".rstrip(),
            f"已实现盈亏: {trade.get('realizedPnl') or '0'}",
            f"成交时间: {stamp:%Y-%m-%d %H:%M:%S} (北京时间)",
            f"订单号: {trade['orderId']}",
            f"成交编号: {trade['id']}",
        ))
