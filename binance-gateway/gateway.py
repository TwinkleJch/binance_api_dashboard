"""在本机持续采集币安 U 本位数据并提供只读缓存接口。"""

import argparse
import hashlib
import os
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path

from api.http_handler import HOST, Handler
from core.service import Gateway
from dashboard_config import ConfigError
from exchange.binance_client import BinanceClient, BinanceError, configure_credentials, load_credentials
from records.cache import Cache
from risk import RiskSettingsStore


PORT = 8766


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default=PORT, type=int)
    parser.add_argument('--cache-dir', type=Path, default=Path(__file__).with_name('data'))
    parser.add_argument('--configure', action='store_true', help='保存只读 API 凭据到 Windows 凭据管理器')
    args = parser.parse_args()
    try:
        if args.configure:
            configure_credentials()
            print('网关凭据已保存。')
            return 0
        key, secret = load_credentials()
        args.cache_dir.mkdir(parents=True, exist_ok=True)
        proxy_file = args.cache_dir / 'ws-proxy.txt'
        ws_proxy = os.getenv('BINANCE_WSS_PROXY')
        if ws_proxy is None and proxy_file.is_file():
            ws_proxy = proxy_file.read_text(encoding='utf-8').strip() or None
        fingerprint = hashlib.sha256(key.encode('ascii')).hexdigest()[:24]
        with ThreadingHTTPServer((HOST, args.port), Handler) as server:
            cache = Cache(args.cache_dir / f'cache-{fingerprint}.sqlite3')
            settings = RiskSettingsStore(args.cache_dir / 'risk-settings.json')
            gateway = server.gateway = Gateway(
                BinanceClient(key, secret, ws_proxy=ws_proxy), cache, settings,
            )
            print(f'币安 U 本位网关 http://{HOST}:{server.server_port}/health', flush=True)
            try:
                gateway.start()
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                gateway.close()
    except (BinanceError, ConfigError, OSError) as error:
        print(f'网关启动失败。{error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
