"""连接币安 U 本位 REST 和私有数据流。"""

import getpass
import hashlib
import hmac
import json
import os
import re
import threading
import time
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import getproxies, proxy_bypass

import requests
import websocket

from dashboard_config import ConfigError, file_api_pair


REST_URL = 'https://fapi.binance.com'
STREAM_HOST = 'fstream.binance.com'
VAULT_TARGET = 'BinanceGateway/ReadOnly'
SHARED_VAULT_TARGET = 'BinanceHoldings/ReadOnly'
LISTEN_ENDPOINT = '/fapi/v1/listenKey'
KEY_PATTERN = re.compile(r'[!-~]+')


class BinanceError(Exception):
    def __init__(self, message, *, code=None, retry_after=0):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


def validate_pair(key, secret):
    pair = key.strip(), secret.strip()
    if not all(KEY_PATTERN.fullmatch(part) for part in pair):
        raise BinanceError('请提供配对的 Binance HMAC API Key 和 API Secret。')
    return pair


def load_credentials():
    key = os.environ.get('BINANCE_API_KEY')
    secret = os.environ.get('BINANCE_API_SECRET')
    if key is not None or secret is not None:
        return validate_pair(key or '', secret or '')
    try:
        pair = file_api_pair()
    except ConfigError as error:
        raise BinanceError(str(error)) from None
    if pair:
        return validate_pair(*pair)
    try:
        import pywintypes
        import win32cred
    except ImportError:
        raise BinanceError('请设置 BINANCE_API_KEY 和 BINANCE_API_SECRET。') from None
    for target in (VAULT_TARGET, SHARED_VAULT_TARGET):
        try:
            saved = win32cred.CredRead(target, win32cred.CRED_TYPE_GENERIC)
            return validate_pair(*json.loads(saved['CredentialBlob'].decode('utf-16-le')))
        except pywintypes.error as error:
            if error.winerror != 1168:
                raise BinanceError('Windows 凭据管理器读取失败。') from None
        except (ValueError, TypeError, AttributeError, KeyError):
            raise BinanceError('凭据格式有误，请运行 --configure。') from None
    raise BinanceError('请运行 --configure 保存只读 API 凭据。')


def configure_credentials():
    try:
        import pywintypes
        import win32cred
    except ImportError:
        raise BinanceError('请设置环境变量，或安装 pywin32 后再配置 Windows 凭据。') from None
    pair = validate_pair(getpass.getpass('API Key: '), getpass.getpass('API Secret: '))
    try:
        win32cred.CredWrite({
            'Type': win32cred.CRED_TYPE_GENERIC,
            'TargetName': VAULT_TARGET,
            'UserName': 'Binance',
            'CredentialBlob': json.dumps(pair),
            'Persist': win32cred.CRED_PERSIST_LOCAL_MACHINE,
        }, 0)
    except pywintypes.error:
        raise BinanceError('Windows 凭据保存失败。') from None


def epoch_ms():
    return time.time_ns() // 1_000_000


class BinanceClient:
    def __init__(self, key, secret, *, ws_proxy=None):
        self.key = key
        self.ws_proxy = ws_proxy
        self.secret = secret.encode('ascii')
        self.offset_ms = 0
        self.time_lock = threading.Lock()
        self.sessions = threading.local()
        self.rate_lock = threading.Lock()
        self.backoff_until = 0.0

    def exchange_ms(self):
        return epoch_ms() + self.offset_ms

    def sync_time(self):
        # 定时校准与签名重试串行，避免较早的请求覆盖新结果。
        with self.time_lock:
            before = epoch_ms()
            data = self._request('GET', '/fapi/v1/time')
            after = epoch_ms()
            server_time = data.get('serverTime') if isinstance(data, dict) else None
            if type(server_time) is not int or server_time <= 0:
                raise BinanceError('币安服务器时间无效。')
            if not 0 <= after - before <= 1000:
                raise BinanceError('币安校时往返延迟异常。')
            self.offset_ms = server_time - (before + after) // 2

    def get(self, endpoint, **params):
        try:
            return self._request('GET', endpoint, params, signed=True)
        except BinanceError as error:
            if error.code != -1021:
                raise
        self.sync_time()
        return self._request('GET', endpoint, params, signed=True)

    def start_stream(self):
        data = self._request('POST', LISTEN_ENDPOINT)
        listen_key = data.get('listenKey') if isinstance(data, dict) else None
        if not isinstance(listen_key, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', listen_key):
            raise BinanceError('币安返回的 listenKey 无效。')
        return listen_key

    def renew_stream(self):
        self._request('PUT', LISTEN_ENDPOINT)

    def asset_index(self):
        return self._request('GET', '/fapi/v1/assetIndex')

    def exchange_info(self):
        return self._request('GET', '/fapi/v1/exchangeInfo')

    def connect_stream(self, listen_key):
        return self._connect(f'/private/ws/{listen_key}')

    def connect_market(self, symbols):
        streams = '/'.join(f"{quote(symbol.lower(), safe='')}@markPrice@1s" for symbol in sorted(symbols))
        return self._connect(f'/market/stream?streams={streams}')

    def _connect(self, path):
        proxy_url = self.ws_proxy
        if proxy_url is None and not proxy_bypass(STREAM_HOST):
            proxies = getproxies()
            proxy_url = proxies.get('wss') or proxies.get('https')
        options = {}
        if proxy_url:
            proxy = urlsplit(proxy_url)
            if proxy.scheme != 'http' or not proxy.hostname:
                raise BinanceError('币安 WebSocket 需要可用的 HTTP CONNECT 代理。')
            options.update(http_proxy_host=proxy.hostname, http_proxy_port=proxy.port or 80)
            if self.ws_proxy:
                # 显式配置的代理优先于系统绕过列表。
                options['http_no_proxy'] = ['localhost', '127.0.0.1', '::1']
            if proxy.username is not None:
                options['http_proxy_auth'] = (unquote(proxy.username), unquote(proxy.password or ''))
        return websocket.create_connection(
            f'wss://{STREAM_HOST}{path}', timeout=6, redirect_limit=0, **options)

    def _request(self, method, endpoint, params=None, *, signed=False):
        with self.rate_lock:
            wait = self.backoff_until - time.monotonic()
        if wait > 0:
            raise BinanceError('币安请求限频，等待退避结束。', retry_after=wait)

        session = getattr(self.sessions, 'session', None)
        if session is None:
            session = self.sessions.session = requests.Session()
        query = ''
        headers = {}
        if signed or endpoint == LISTEN_ENDPOINT:
            headers['X-MBX-APIKEY'] = self.key
        if signed:
            query = urlencode({**(params or {}), 'recvWindow': 10000, 'timestamp': self.exchange_ms()})
            signature = hmac.new(self.secret, query.encode('ascii'), hashlib.sha256).hexdigest()
            query += '&signature=' + signature
        try:
            response = session.request(method, REST_URL + endpoint, params=query, headers=headers,
                                       timeout=(4, 6), allow_redirects=False)
        except requests.RequestException:
            raise BinanceError(f'连接币安失败或超时（{endpoint}）。') from None
        try:
            data = response.json()
        except ValueError:
            data = None
        code = data.get('code') if isinstance(data, dict) else None
        status = response.status_code
        if status in (418, 429) or code == -1003:
            try:
                delay = max(1, int(response.headers['Retry-After']))
            except (KeyError, ValueError):
                delay = 180 if status == 418 else 60
            with self.rate_lock:
                self.backoff_until = max(self.backoff_until, time.monotonic() + delay)
            raise BinanceError(f'币安请求限频（{endpoint}）。', code=code, retry_after=delay)
        if code in (-2014, -2015):
            raise BinanceError('币安拒绝认证，请检查 API 权限或 IP 白名单。', code=code)
        if not 200 <= status < 300 or isinstance(code, int) and code < 0:
            reason = f'，币安错误码 {code}' if isinstance(code, int) else ''
            raise BinanceError(f'币安接口失败（{endpoint}，HTTP {status}{reason}）。', code=code)
        if data is None:
            raise BinanceError(f'币安返回的 JSON 无效（{endpoint}）。')
        return data
