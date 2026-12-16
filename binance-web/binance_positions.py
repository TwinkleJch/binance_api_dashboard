"""查询 Binance.com 持仓和余额，可作为命令或 Python 模块使用。"""

import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


# 独立复制看板目录时仍可使用环境变量和 Windows 凭据。
GATEWAY_DIR = Path(__file__).resolve().parents[1] / 'binance-gateway'
if (GATEWAY_DIR / 'dashboard_config.py').is_file():
    sys.path.insert(0, str(GATEWAY_DIR))
    try:
        from dashboard_config import ConfigError, file_api_pair
    finally:
        sys.path.pop(0)
else:
    file_api_pair = None


VAULT_NAME = 'BinanceHoldings/ReadOnly'
DEFAULT_ACCOUNTS = ('um', 'cm', 'spot', 'margin')
LABELS = {'um': 'U 本位合约', 'cm': '币本位合约', 'spot': '现货',
          'margin': '现货全仓杠杆', 'portfolio': '统一账户'}
HOSTS = {'api': 'api.binance.com', 'sapi': 'api.binance.com', 'fapi': 'fapi.binance.com',
         'dapi': 'dapi.binance.com', 'papi': 'papi.binance.com'}
CLOCKS = {'api': '/api/v3/time', 'sapi': '/api/v3/time', 'fapi': '/fapi/v1/time',
          'dapi': '/dapi/v1/time', 'papi': '/fapi/v1/time'}
ERRORS = {-2015: '请核对密钥、IP 白名单及所选账户的读取权限', -2014: 'API Key 格式有误',
          -1021: '签名时间超出币安接受窗口', -1022: '签名校验失败，请核对配对的密钥',
          -3003: '该杠杆账户尚未开通', 418: '币安已临时限制访问', 429: '币安请求限频'}


class QueryError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def credentials(key, secret):
    pair = (key.strip(), secret.strip())
    if not all(re.fullmatch(r'[!-~]+', value) for value in pair):
        raise QueryError('credentials', '请提供配对的 HMAC API Key 和 API Secret。')
    return pair


def windows_vault():
    if os.name != 'nt':
        raise QueryError('credentials', '请设置 BINANCE_API_KEY 和 BINANCE_API_SECRET。')
    try:
        import pywintypes
        import win32cred
    except ImportError:
        raise QueryError('credentials', '使用 Windows 凭据管理器需安装 pywin32，也可设置两个密钥环境变量。') from None
    return win32cred, pywintypes.error


def save_credentials(key, secret):
    pair = credentials(key, secret)
    vault, vault_error = windows_vault()
    try:
        vault.CredWrite({'Type': vault.CRED_TYPE_GENERIC, 'TargetName': VAULT_NAME,
                         'UserName': 'Binance', 'CredentialBlob': json.dumps(pair),
                         'Persist': vault.CRED_PERSIST_LOCAL_MACHINE}, 0)
    except vault_error as error:
        raise QueryError('credentials', f'Windows 保存凭据失败（{error.winerror}）。') from None


def load_credentials():
    key, secret = os.getenv('BINANCE_API_KEY'), os.getenv('BINANCE_API_SECRET')
    if key is not None or secret is not None:
        return credentials(key or '', secret or '')
    if file_api_pair is not None:
        try:
            pair = file_api_pair()
        except ConfigError as error:
            raise QueryError('credentials', str(error)) from None
        if pair:
            return credentials(*pair)
    vault, vault_error = windows_vault()
    try:
        saved = vault.CredRead(VAULT_NAME, vault.CRED_TYPE_GENERIC)
        key, secret = json.loads(saved['CredentialBlob'].decode('utf-16-le'))
        return credentials(key, secret)
    except vault_error as error:
        if error.winerror == 1168:
            raise QueryError('credentials', '请先运行 --configure 或设置两个密钥环境变量。') from None
        raise QueryError('credentials', f'Windows 读取凭据失败（{error.winerror}）。') from None
    except (ValueError, AttributeError, TypeError, KeyError):
        raise QueryError('credentials', '已保存的凭据格式有误，请重新运行 --configure。') from None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 签名和 API Key 仅发给原定的币安域名。
        return None


class BinanceReader:
    def __init__(self, api_key, api_secret):
        self._key, secret = credentials(api_key, api_secret)
        self._secret = secret.encode('ascii')
        self._opener = build_opener(_NoRedirect())
        self._clock_offsets = {}

    def _request(self, endpoint, query='', signed=False):
        host = HOSTS[endpoint.split('/')[1]]
        url = f'https://{host}{endpoint}' + ('?' + query if query else '')
        headers = {'User-Agent': 'BinanceHoldings/1', 'Cache-Control': 'no-cache'}
        if signed:
            headers['X-MBX-APIKEY'] = self._key
        try:
            with self._opener.open(Request(url, headers=headers, method='GET'), timeout=10) as response:
                payload = json.load(response)
        except HTTPError as error:
            code = error.code
            with error:
                try:
                    body = json.load(error)
                    if isinstance(body, dict) and isinstance(body.get('code'), int):
                        code = body['code']
                except (ValueError, OSError, HTTPException):
                    pass
            raise QueryError(code, ERRORS.get(code, f'币安拒绝请求（HTTP {error.code}）')) from None
        except (URLError, OSError, HTTPException):
            raise QueryError('network', f'连接 {host} 失败或超时') from None
        except ValueError:
            raise QueryError('response', '币安返回内容无法解析为 JSON') from None
        if isinstance(payload, dict) and isinstance(payload.get('code'), int) and payload['code'] < 0:
            code = payload['code']
            raise QueryError(code, ERRORS.get(code, '币安返回业务错误'))
        return payload

    def asset_index(self):
        """读取联合保证金各资产兑美元的买卖折算价。"""
        return self._request('/fapi/v1/assetIndex')

    def public_get(self, endpoint, **params):
        """读取无需签名的公开行情接口。"""
        return self._request(endpoint, urlencode(params))

    def get(self, endpoint, **params):
        clock = CLOCKS[endpoint.split('/')[1]]
        for attempt in range(2):
            try:
                if clock not in self._clock_offsets:
                    start = time.monotonic_ns() // 1_000_000
                    server_time = int(self._request(clock)['serverTime'])
                    end = time.monotonic_ns() // 1_000_000
                    self._clock_offsets[clock] = server_time - (start + end) // 2
                timestamp = time.monotonic_ns() // 1_000_000 + self._clock_offsets[clock]
                query = urlencode({**params, 'recvWindow': 10000, 'timestamp': timestamp})
                signature = hmac.new(self._secret, query.encode('ascii'), hashlib.sha256).hexdigest()
                return self._request(endpoint, f'{query}&signature={signature}', signed=True)
            except QueryError as error:
                if attempt or error.code not in (-1021, 'network', 502, 503, 504):
                    raise
                if error.code == -1021:
                    self._clock_offsets.pop(clock, None)


def selected_fields(row, names):
    return {k: row[k] for k in names.split() if k in row}


def nonzero_rows(rows, amounts, fields):
    if not isinstance(rows, list):
        raise ValueError('rows')
    return [selected_fields(row, fields) for row in rows
            if any(Decimal(row[k]) != 0 for k in amounts.split())]


def positions(rows):
    active = nonzero_rows(rows, 'positionAmt', 'symbol positionSide positionAmt marginAsset entryPrice markPrice '
                          'unRealizedProfit liquidationPrice notional notionalValue maintMargin marginType leverage')
    if not all(p.get('symbol') for p in active):
        raise ValueError('symbol')
    return active


def futures_account(data, multi_assets=False):
    totals = selected_fields(data, 'totalWalletBalance totalUnrealizedProfit totalMarginBalance totalMaintMargin availableBalance')
    totals['assets'] = nonzero_rows(data['assets'], 'walletBalance unrealizedProfit maintMargin',
                                    'asset walletBalance crossWalletBalance crossUnPnl marginBalance maintMargin')
    if multi_assets is True:
        equity = Decimal(data['totalMarginBalance'])
        maintenance = Decimal(data['totalMaintMargin'])
        totals['marginRatioPct'] = format(100 * maintenance / equity, '.6f') if equity > 0 else None
    return totals


def margin_account(data):
    result = selected_fields(data, 'accountType marginLevel totalAssetOfBtc totalLiabilityOfBtc totalNetAssetOfBtc')
    result['assets'] = nonzero_rows(data['userAssets'], 'free locked borrowed interest', 'asset free locked borrowed interest netAsset')
    return result


def settings(rows):
    if not isinstance(rows, list):
        raise ValueError('symbolConfig')
    return {r['symbol']: {'marginType': r['marginType'], 'leverage': r['leverage']} for r in rows}


def get_holdings(accounts=DEFAULT_ACCOUNTS, *, client=None):
    """返回选定账户的快照。查询失败的部分为 None，具体原因保存在 errors 中。"""
    accounts = tuple(dict.fromkeys([accounts] if isinstance(accounts, str) else accounts))
    if not accounts or any(a not in LABELS for a in accounts):
        raise ValueError('账户选项为 um、cm、spot、margin、portfolio。')
    if client is None:
        client = BinanceReader(*load_credentials())
    results, errors = {}, {}

    def read(label, route, decode, **params):
        try:
            return decode(client.get(route, **params))
        except QueryError as error:
            errors[label] = {'code': error.code, 'message': str(error)}
        except (KeyError, ValueError, TypeError, InvalidOperation):
            errors[label] = {'code': 'response', 'message': '币安响应字段或金额格式异常'}
        return None

    for account in accounts:
        section = results[account] = {}
        if account in ('um', 'cm'):
            prefix = '/fapi/v3' if account == 'um' else '/dapi/v1'
            section['positions'] = read(account + '.positions', prefix + '/positionRisk', positions)
            if account == 'um':
                section['multiAssetsMargin'] = read('um.mode', '/fapi/v1/multiAssetsMargin', lambda d: d['multiAssetsMargin'])
                if section['positions']:
                    config = read('um.settings', '/fapi/v1/symbolConfig', settings)
                    if config is not None:
                        for pos in section['positions']:
                            pos.update(config.get(pos['symbol'], {}))
                        if any(pos['symbol'] not in config for pos in section['positions']):
                            errors['um.settings'] = {'code': 'response', 'message': '部分持仓的杠杆与模式未返回'}
            section['summary'] = read(account + '.summary', prefix + '/account',
                                      lambda data: futures_account(data, section.get('multiAssetsMargin')))
        elif account == 'spot':
            section['assets'] = read('spot.assets', '/api/v3/account', lambda d: nonzero_rows(
                d['balances'], 'free locked', 'asset free locked'), omitZeroBalances='true')
        elif account == 'margin':
            section['summary'] = read('margin.summary', '/sapi/v1/margin/account', margin_account)
        else:
            section['summary'] = read('portfolio.summary', '/papi/v1/account', lambda d: selected_fields(
                d, 'accountStatus uniMMR accountEquity accountMaintMargin actualEquity'))
            for kind in ('um', 'cm'):
                section[kind + 'Positions'] = read(f'portfolio.{kind}Positions', f'/papi/v1/{kind}/positionRisk', positions)
    now = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')
    return {'asOf': now, 'accounts': results, 'errors': errors}


def table(headers, rows):
    def width(text):
        return sum(2 if unicodedata.east_asian_width(c) in ('F', 'W') else 1 for c in text)
    lines = [headers, *rows]
    widths = [max(width(cell) for cell in column) for column in zip(*lines)]
    return '\n'.join('  '.join(cell + ' ' * (n - width(cell)) for cell, n in zip(line, widths)).rstrip() for line in lines)


def position_table(rows):
    cells = []
    for row in rows:
        qty = Decimal(row['positionAmt'])
        side = row.get('positionSide', 'BOTH')
        direction = '多' if side == 'LONG' or (side == 'BOTH' and qty > 0) else '空'
        liquidation = row.get('liquidationPrice')
        cells.append([row['symbol'], direction, str(abs(qty)), str(row.get('leverage', '—')),
                      str(row.get('marginType', '—')), row.get('entryPrice', '—'), row.get('markPrice', '—'),
                      row.get('unRealizedProfit', '—'), row.get('marginAsset', '—'),
                      liquidation if liquidation and Decimal(liquidation) else '—'])
    return table(['合约', '方向', '数量', '杠杆', '模式', '开仓均价', '标记价', '浮动盈亏', '保证金币种', '参考强平价'], cells)


def display(snapshot):
    blocks = [f"查询时间  {snapshot['asOf']}"]
    for name, section in snapshot['accounts'].items():
        lines = [LABELS[name]]
        for field in ('positions', 'umPositions', 'cmPositions'):
            rows = section.get(field)
            if rows is not None:
                if name == 'portfolio':
                    lines.append(LABELS[field[:2]])
                lines.append(position_table(rows) if rows else '无未平仓合约')
        summary = section.get('summary') or {}
        if name == 'um' and section.get('multiAssetsMargin') is not None:
            lines.append('联合保证金' if section['multiAssetsMargin'] else '单资产保证金')
        if 'marginRatioPct' in summary:
            ratio = summary['marginRatioPct']
            lines.append(f"保证金余额 {summary['totalMarginBalance']} USD    维持保证金 {summary['totalMaintMargin']} USD    "
                         + ('保证金比率 ' + ratio + '%' if ratio is not None else '保证金比率未定义'))
        if name == 'portfolio' and 'uniMMR' in summary:
            lines.append(f"uniMMR  {summary['uniMMR']}")
        if name == 'margin' and 'totalLiabilityOfBtc' in summary:
            lines.append(f"借款本息合计  {summary['totalLiabilityOfBtc']} BTC 等值")
        if name in ('spot', 'margin'):
            rows = section.get('assets') if name == 'spot' else summary.get('assets')
            if rows is not None:
                fields, headers = ['asset', 'free', 'locked'], ['资产', '可用', '冻结']
                if name == 'margin':
                    fields += ['borrowed', 'interest', 'netAsset']
                    headers += ['借款', '未还利息', '净资产']
                lines.append(table(headers, [[r.get(k, '—') for k in fields] for r in rows]) if rows else '无非零余额')
        blocks.append('\n'.join(lines))
    for label, error in snapshot['errors'].items():
        blocks.append(f"{label} 查询失败（{error['code']}） {error['message']}")
    return '\n\n'.join(blocks)


def main(*, only_account=None):
    description = __doc__ if only_account is None else f'查询币安 {LABELS[only_account]}的持仓和保证金。'
    parser = argparse.ArgumentParser(description=description)
    if only_account is None:
        parser.add_argument('--account', nargs='+', choices=LABELS, default=DEFAULT_ACCOUNTS, help='选择一个或多个账户')
    else:
        parser.set_defaults(account=(only_account,))
    parser.add_argument('--json', action='store_true', help='输出 UTF-8 JSON')
    parser.add_argument('--configure', action='store_true', help='在 Windows 凭据管理器保存或更换密钥')
    args = parser.parse_args()
    try:
        if args.configure:
            save_credentials(getpass.getpass('API Key: '), getpass.getpass('API Secret: '))
            print(f'已保存到 Windows 凭据管理器  {VAULT_NAME}')
            return 0
        snapshot = get_holdings(args.account)
    except QueryError as error:
        print(str(error), file=sys.stderr)
        return 2
    if args.json:
        sys.stdout.buffer.write((json.dumps(snapshot, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    else:
        print(display(snapshot))
    return 1 if snapshot['errors'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
