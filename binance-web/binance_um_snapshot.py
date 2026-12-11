"""导出 U 本位全仓价格试算所需的账户、折算价和风险档位快照。"""

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from binance_positions import BinanceReader, QueryError, load_credentials


def read_cross_account(reader):
    """从同一份币安账户响应提取全仓金额和持仓，附上快照所需的资产余额。"""
    multi_assets = reader.get('/fapi/v1/multiAssetsMargin')['multiAssetsMargin']
    if multi_assets is not True:
        raise ValueError('当前账户未启用 U 本位联合保证金。')
    config = {r['symbol']: r['marginType'] for r in reader.get('/fapi/v1/symbolConfig')}
    risk = reader.get('/fapi/v3/positionRisk')
    account = reader.get('/fapi/v3/account')
    as_of = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')
    return cross_account_sample(account, risk, config, multi_assets, as_of)


def cross_account_sample(account, risk_rows, config, multi_assets, as_of):
    if multi_assets is not True:
        raise ValueError('当前账户未启用 U 本位联合保证金。')
    risk = {(r['symbol'], r['positionSide']): r for r in risk_rows}
    positions = []
    for row in account['positions']:
        qty = Decimal(row['positionAmt'])
        if not qty:
            continue
        symbol, side = row['symbol'], row['positionSide']
        margin_type = config.get(symbol)
        if not margin_type:
            raise ValueError(f'正在读取 {symbol} 的保证金模式。')
        if margin_type.upper() != 'CROSSED':
            raise ValueError(f'{symbol} 是逐仓，无法按全仓联合保证金汇总。')
        detail = risk.get((symbol, side))
        if detail is None or Decimal(detail['positionAmt']) != qty:
            raise ValueError('读取期间持仓发生变化，请再运行一次。')
        asset = detail['marginAsset']
        # 用同一账户响应的名义价值反推标记价，避免拼入另一时刻的行情。
        mark = abs(Decimal(row['notional']) / qty).quantize(Decimal('0.00000001'))
        if mark <= 0:
            raise ValueError(f'{symbol} 缺少有效标记价。')
        positions.append({'symbol': symbol, 'side': side, 'asset': asset, 'qty': str(qty),
                          'entry': detail['entryPrice'], 'mark': format(mark, 'f'),
                          'pnl': row['unrealizedProfit'], 'mm': row['maintMargin']})
    totals = {'equity': account['totalMarginBalance'], 'mm': account['totalMaintMargin'],
              'pnl': account['totalUnrealizedProfit']}
    return {'asOf': as_of, 'account': totals, 'positions': positions}, account['assets']


def build_snapshot(reader, data, balance_rows):
    """在看板的同一次账户读数上补齐试算所需的折算价和风险档位。"""
    if not data['positions']:
        return scenario_sample(data, balance_rows, {}, {})
    brackets = {r['symbol']: r['brackets'] for r in reader.get('/fapi/v1/leverageBracket')}
    tiers_at = time.time_ns() // 1_000_000
    quotes = {r['symbol']: r for r in reader.asset_index()}
    rates_at = time.time_ns() // 1_000_000
    snapshot = scenario_sample(data, balance_rows, brackets, quotes)
    snapshot['referenceStatus'] = {
        'tiers': {'asOf': tiers_at, 'validUntil': tiers_at + 600_000, 'stale': False},
        'rates': {'asOf': rates_at, 'validUntil': rates_at + 45_000, 'stale': False},
    }
    return snapshot


def scenario_sample(data, balance_rows, brackets, quotes):
    snapshot = {'schema': 'binance-um-scenario/1', **data, 'assets': {}, 'tiers': {}}
    balances = {r['asset']: r for r in balance_rows}
    assets, tiers = snapshot['assets'], snapshot['tiers']
    for position in data['positions']:
        symbol, asset = position['symbol'], position['asset']
        if asset not in assets:
            quote = quotes[asset + 'USD']
            assets[asset] = {'equity': balances[asset]['marginBalance'],
                             'bid': quote['bidRate'], 'ask': quote['askRate']}
        if symbol not in tiers:
            tiers[symbol] = [{'floor': t['notionalFloor'], 'cap': t['notionalCap'],
                              'rate': t['maintMarginRatio'], 'cum': t['cum']}
                             for t in brackets[symbol]]
    snapshot['positions'] = sorted(data['positions'], reverse=True,
                                   key=lambda p: Decimal(p['mm']) * Decimal(assets[p['asset']]['ask']))
    return snapshot


def fetch_snapshot(reader):
    return build_snapshot(reader, *read_cross_account(reader))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', nargs='?', type=Path, default=Path('binance_um_snapshot.json'),
                        help='输出 JSON 路径，默认为当前目录下的 binance_um_snapshot.json')
    args = parser.parse_args()
    temporary = None
    try:
        data = fetch_snapshot(BinanceReader(*load_credentials()))
        with tempfile.NamedTemporaryFile('w', dir=args.output.parent, encoding='utf-8', delete=False) as f:
            temporary = Path(f.name)
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write('\n')
        os.replace(temporary, args.output)
    except (QueryError, ValueError, KeyError, InvalidOperation, OSError) as error:
        print(f'快照生成失败：{error}', file=sys.stderr)
        return 1
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(f"{data['asOf']}  {len(data['positions'])} 笔持仓  {args.output.resolve()}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
