"""本机风险设置与 U 本位联合保证金情景试算。"""

import json
import os
import re
import tempfile
import threading
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path


SYMBOL_PATTERN = re.compile(r'[A-Z0-9_]{1,30}')
CENT = Decimal('0.01')
BUFFER_PRECISION = Decimal('0.00000001')
QUOTE_MAX_AGE_MS = 5_000
QUOTE_MAX_LEAD_MS = 1_000
MAX_SETTINGS_AMOUNT = Decimal('90071992547409.91')


class ScenarioUnavailable(ValueError):
    pass


class UnsupportedMarginMode(ValueError):
    pass


def decimal_value(value, label, *, positive=False):
    if isinstance(value, bool) or value is None:
        raise ValueError(f'{label} 必须是有限数字。')
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f'{label} 必须是有限数字。') from None
    if not result.is_finite() or (positive and result <= 0):
        qualifier = '大于零的有限数字' if positive else '有限数字'
        raise ValueError(f'{label} 必须是{qualifier}。')
    if result and not -100 <= result.adjusted() <= 100:
        raise ValueError(f'{label} 超出可计算范围。')
    return result


def decimal_text(value):
    if not value:
        return '0'
    text = format(value, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text or '0'


def validate_risk_settings(payload):
    if not isinstance(payload, dict):
        raise ValueError('设置必须是 JSON 对象。')
    unknown = set(payload) - {'initialBuffer', 'fundingBuffer'}
    if unknown:
        raise ValueError('设置包含不支持的字段。')

    result = {}
    for field, label in (('initialBuffer', '起始缓冲'), ('fundingBuffer', '入金线')):
        value = payload.get(field)
        if value is None:
            result[field] = None
            continue
        amount = decimal_value(value, label, positive=True)
        if amount > MAX_SETTINGS_AMOUNT:
            raise ValueError(f'{label} 超出可保存范围。')
        cents = amount.quantize(CENT)
        if amount != cents:
            raise ValueError(f'{label}最多保留两位小数。')
        result[field] = format(cents, '.2f')

    initial = result['initialBuffer']
    funding = result['fundingBuffer']
    if initial is not None and funding is not None and Decimal(funding) >= Decimal(initial):
        raise ValueError('入金线必须低于起始缓冲。')
    return result


class RiskSettingsStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else None
        self.lock = threading.RLock()
        self.settings = {'initialBuffer': None, 'fundingBuffer': None}
        self.saved = False
        self.updated_at = None
        self.error = None
        self._load()

    def _load(self):
        if self.path is None or not self.path.is_file():
            return
        try:
            payload = json.loads(self.path.read_text(encoding='utf-8'))
            if not isinstance(payload, dict):
                raise ValueError('风险设置文件必须是 JSON 对象。')
            self.settings = validate_risk_settings({
                'initialBuffer': payload.get('initialBuffer'),
                'fundingBuffer': payload.get('fundingBuffer'),
            })
            self.saved = payload.get('saved') is True
            updated_at = payload.get('updatedAt')
            self.updated_at = updated_at if isinstance(updated_at, int) and not isinstance(updated_at, bool) else None
        except (OSError, ValueError, TypeError):
            self.error = '本机风险设置文件无法读取。'

    def read(self):
        with self.lock:
            return {
                **self.settings,
                'saved': self.saved,
                'updatedAt': self.updated_at,
                'error': self.error,
            }

    def update(self, payload, updated_at, *, if_unsaved=False):
        if not isinstance(payload, dict) or not payload:
            raise ValueError('请提供起始缓冲或入金线。')
        with self.lock:
            if if_unsaved and self.saved:
                return self.read()
            settings = validate_risk_settings({**self.settings, **payload})
            stored = {**settings, 'saved': True, 'updatedAt': updated_at}
            if self.path is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode='w', encoding='utf-8', dir=self.path.parent, delete=False
                    ) as target:
                        temporary = Path(target.name)
                        json.dump(stored, target, ensure_ascii=False, allow_nan=False)
                        target.write('\n')
                    os.replace(temporary, self.path)
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
            self.settings = settings
            self.saved = True
            self.updated_at = updated_at
            self.error = None
            return self.read()


def _find_tier(tiers, notional):
    for index, tier in enumerate(tiers):
        floor = Decimal(tier['floor'])
        cap = Decimal(tier['cap'])
        if notional >= floor and (notional < cap or index == len(tiers) - 1 and notional == cap):
            return index, tier
    return None, None


def _position_tiers(rows):
    bands = []
    for row in rows:
        tier = {
            'floor': decimal_text(decimal_value(row['notionalFloor'], '风险档位起点')),
            'cap': decimal_text(decimal_value(row['notionalCap'], '风险档位上限')),
            'rate': decimal_text(decimal_value(row['maintMarginRatio'], '维持保证金率')),
            'cum': decimal_text(decimal_value(row['cum'], '风险档位扣减额')),
        }
        if (Decimal(tier['cap']) <= Decimal(tier['floor']) or
                Decimal(tier['floor']) != (Decimal(bands[-1]['cap']) if bands else 0) or
                Decimal(tier['rate']) <= 0 or Decimal(tier['cum']) < 0):
            raise ScenarioUnavailable('风险档位不连续或字段无效。')
        bands.append(tier)
    if not bands:
        raise ScenarioUnavailable('缺少维持保证金档位。')
    return bands


def build_scenario_snapshot(live, risk_settings):
    if live.get('multiAssets') is not True:
        raise UnsupportedMarginMode('账户未启用 U 本位联合保证金模式。')
    if live.get('stale') or live.get('reconciling') or not live.get('privateConnected'):
        raise ScenarioUnavailable('账户快照正在校准或数据流未连接。')

    as_of = live.get('asOf')
    if isinstance(as_of, bool) or not isinstance(as_of, int) or as_of <= 0:
        raise ScenarioUnavailable('账户样本时间无效。')
    account = live.get('account')
    rows = live.get('positions')
    reference = live.get('reference') or {}
    statuses = reference.get('status') or {}
    if not isinstance(account, dict) or not isinstance(rows, list):
        raise ScenarioUnavailable('账户或持仓快照不完整。')
    if rows and (not live.get('marketReady') or any(status.get('stale') for status in statuses.values())):
        raise ScenarioUnavailable('美元折算价或维持保证金档位尚未就绪。')

    settings = live.get('marginTypes') or {}
    account_rows = {
        (row.get('symbol'), row.get('positionSide')): row
        for row in account.get('positions', [])
        if row.get('symbol') and row.get('positionSide')
    }
    balance_rows = {row.get('asset'): row for row in account.get('assets', []) if row.get('asset')}
    raw_tiers = reference.get('tiers') or {}
    raw_rates = reference.get('rates') or {}
    positions = []
    assets = {}
    tiers = {}

    for row in rows:
        symbol = row.get('symbol')
        side = row.get('positionSide')
        margin_type = settings.get(symbol)
        if not symbol or not side or not isinstance(margin_type, str):
            raise ScenarioUnavailable('持仓或保证金类型尚未就绪。')
        if margin_type.upper() != 'CROSSED':
            raise UnsupportedMarginMode(f'{symbol} 试算仅支持全仓模式。')
        account_position = account_rows.get((symbol, side))
        if account_position is None:
            raise ScenarioUnavailable(f'{symbol} 的账户与持仓样本无法对齐。')

        quantity = decimal_value(row.get('positionAmt'), f'{symbol} 持仓数量')
        if quantity == 0:
            continue
        account_quantity = decimal_value(account_position.get('positionAmt'), f'{symbol} 账户持仓数量')
        if quantity != account_quantity:
            raise ScenarioUnavailable(f'{symbol} 的账户与持仓样本无法对齐。')

        asset = row.get('marginAsset')
        balance = balance_rows.get(asset)
        quote = raw_rates.get(f'{asset}USD')
        if not asset or balance is None or quote is None:
            raise ScenarioUnavailable(f'{symbol} 的保证金资产折算数据不完整。')
        bid = decimal_value(quote.get('bidRate'), f'{asset} 美元买入折算价', positive=True)
        ask = decimal_value(quote.get('askRate'), f'{asset} 美元卖出折算价', positive=True)
        if ask < bid:
            raise ScenarioUnavailable(f'{asset} 美元折算报价无效。')
        assets[asset] = {
            'equity': decimal_text(decimal_value(balance.get('marginBalance'), f'{asset} 余额')),
            'bid': decimal_text(bid),
            'ask': decimal_text(ask),
        }

        notional_value = decimal_value(account_position.get('notional'), f'{symbol} 名义价值')
        mark = abs(notional_value / quantity).quantize(BUFFER_PRECISION, rounding=ROUND_HALF_UP)
        entry = decimal_value(row.get('entryPrice'), f'{symbol} 开仓价', positive=True)
        pnl = decimal_value(account_position.get('unrealizedProfit'), f'{symbol} 未实现盈亏')
        maintenance = decimal_value(account_position.get('maintMargin'), f'{symbol} 维持保证金')
        if mark <= 0 or maintenance < 0:
            raise ScenarioUnavailable(f'{symbol} 的标记价或维持保证金无效。')

        if symbol not in tiers:
            source_tiers = raw_tiers.get(symbol)
            if not isinstance(source_tiers, list):
                raise ScenarioUnavailable(f'{symbol} 缺少维持保证金档位。')
            tiers[symbol] = _position_tiers(source_tiers)
        band_index, band = _find_tier(tiers[symbol], abs(quantity) * mark)
        if band is None:
            raise ScenarioUnavailable(f'{symbol} 当前名义价值超出最高风险档位。')
        estimated = abs(quantity) * mark * Decimal(band['rate']) - Decimal(band['cum'])
        tolerance = max(Decimal('0.00001'), maintenance * Decimal('0.000001'))
        if abs(estimated - maintenance) > tolerance:
            raise ScenarioUnavailable(f'{symbol} 的风险档位与币安维持保证金不一致。')

        positions.append({
            'symbol': symbol,
            'side': side,
            'asset': asset,
            'qty': decimal_text(quantity),
            'mark': decimal_text(mark),
            'entry': decimal_text(entry),
            'pnl': decimal_text(pnl),
            'mm': decimal_text(maintenance),
        })

    positions.sort(
        key=lambda position: Decimal(position['mm']) * Decimal(assets[position['asset']]['ask']),
        reverse=True,
    )
    totals = {
        'equity': decimal_text(decimal_value(account.get('totalMarginBalance'), '账户权益')),
        'mm': decimal_text(decimal_value(account.get('totalMaintMargin'), '账户维持保证金')),
        'pnl': decimal_text(decimal_value(account.get('totalUnrealizedProfit'), '账户未实现盈亏')),
    }
    return {
        'schema': 'binance-um-scenario/1',
        'asOf': as_of,
        'account': totals,
        'assets': assets,
        'tiers': tiers,
        'positions': positions,
        'referenceStatus': statuses,
        'accountStale': False,
        'stale': False,
        'source': 'gateway',
        'valuationBasis': 'account-snapshot',
        'marketAsOf': None,
        'marketPrices': {},
        'quoteAsOf': {},
        'marketError': None,
        'riskSettings': risk_settings,
    }


def _position_key(row):
    return row['symbol'], row['side']


def _parse_prices(payload, positions, current_prices):
    prices = dict(current_prices)
    supplied = payload.get('prices', {})
    if not isinstance(supplied, dict):
        raise ValueError('prices 必须是合约代码到价格的 JSON 对象。')
    symbols = {row['symbol'] for row in positions}
    for symbol, value in supplied.items():
        if not isinstance(symbol, str) or not SYMBOL_PATTERN.fullmatch(symbol) or symbol not in symbols:
            raise ValueError(f'{symbol} 不在当前持仓中。')
        prices[symbol] = decimal_value(value, f'{symbol} 试算价格', positive=True)
    return prices


def _parse_additions(rows, positions):
    if not isinstance(rows, list) or len(rows) > 1000:
        raise ValueError('additions 必须是最多包含 1000 项的数组。')
    available = {}
    for position in positions:
        available.setdefault(position['symbol'], []).append(position)
    parsed = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('每笔模拟加仓都必须是 JSON 对象。')
        if set(row) - {'symbol', 'side', 'price', 'quantity'}:
            raise ValueError('模拟加仓仅支持 symbol、side、price 和 quantity。')
        symbol = row.get('symbol')
        if not isinstance(symbol, str) or not SYMBOL_PATTERN.fullmatch(symbol):
            raise ValueError('模拟加仓需要有效的 symbol。')
        candidates = available.get(symbol, [])
        side = row.get('side')
        if side is not None:
            candidates = [position for position in candidates if position['side'] == side]
        if len(candidates) != 1:
            raise ValueError(f'{symbol} 有多个或没有可试算仓位，请提供正确的 side。')
        price = decimal_value(row.get('price'), f'{symbol} 加仓成交价', positive=True)
        quantity = decimal_value(row.get('quantity'), f'{symbol} 加仓数量', positive=True)
        parsed.append({
            'symbol': symbol,
            'side': candidates[0]['side'],
            'price': price,
            'quantity': quantity,
        })
    return parsed


def _scenario_prices(payload, positions, previous, additions):
    prices = dict(previous)
    for row in additions:
        prices[row['symbol']] = row['price']
    return _parse_prices(payload, positions, prices)


def _account_risk(equity, pnl, mm, has_positions, settings):
    buffer = (equity - mm).quantize(BUFFER_PRECISION, rounding=ROUND_HALF_UP) if mm is not None else None
    ratio = mm / equity * 100 if equity > 0 and mm is not None else None
    initial = settings.get('initialBuffer')
    funding = settings.get('fundingBuffer')
    progress = (
        max(Decimal(0), Decimal(initial) - buffer) / Decimal(initial) * 100
        if initial is not None and buffer is not None and has_positions else None
    )
    funding_gap = buffer - Decimal(funding) if funding is not None and buffer is not None else None
    funding_equity = mm + Decimal(funding) if funding is not None and mm is not None else None
    return {
        'equity': decimal_text(equity),
        'pnl': decimal_text(pnl),
        'maintenanceMargin': decimal_text(mm) if mm is not None else None,
        'marginRatio': decimal_text(ratio) if ratio is not None else None,
        'remainingBuffer': decimal_text(buffer) if buffer is not None else None,
        'bufferProgress': decimal_text(progress) if progress is not None else None,
        'fundingLine': funding,
        'fundingLineEquity': decimal_text(funding_equity) if funding_equity is not None else None,
        'fundingGap': decimal_text(funding_gap) if funding_gap is not None else None,
        'atFundingLine': has_positions and funding_gap <= 0 if funding_gap is not None else None,
        'liquidationLineReached': has_positions and buffer <= 0 if buffer is not None else None,
    }


def _evaluate(snapshot, settings, prices, additions, *, include_additions=True):
    positions = snapshot['positions']
    grouped_additions = {_position_key(row): [] for row in positions}
    for row in additions:
        key = row['symbol'], row['side']
        grouped_additions[key].append(row)

    converted = {
        asset: {
            'equity': Decimal(quote['equity']),
            'bid': Decimal(quote['bid']),
            'ask': Decimal(quote['ask']),
        }
        for asset, quote in snapshot['assets'].items()
    }
    pnl_changes = {}
    maintenance = Decimal(snapshot['account']['mm'])
    rows = []
    incomplete_tier = False

    for position in positions:
        key = _position_key(position)
        original_quantity = Decimal(position['qty'])
        original_mark = Decimal(position['mark'])
        mark = prices.get(position['symbol'], original_mark)
        records = grouped_additions[key]
        original_size = abs(original_quantity)
        added_size = sum((record['quantity'] for record in records), Decimal(0))
        added_value = sum((record['quantity'] * record['price'] for record in records), Decimal(0))
        total_size = original_size + added_size
        average_entry = (
            (original_size * Decimal(position['entry']) + added_value) / total_size
            if total_size else Decimal(position['entry'])
        )
        direction = Decimal(1) if original_quantity > 0 else Decimal(-1)
        notional = total_size * mark
        added_pnl = direction * (added_size * mark - added_value)
        pnl = Decimal(position['pnl']) + original_quantity * (mark - original_mark) + added_pnl
        tier_index, tier = _find_tier(snapshot['tiers'][position['symbol']], notional)
        error = None
        if tier is None:
            current_mm = None
            incomplete_tier = True
            error = '名义价值超出最高风险档位。'
        else:
            current_mm = (
                Decimal(position['mm'])
                if not records and mark == original_mark
                else max(Decimal(0), notional * Decimal(tier['rate']) - Decimal(tier['cum']))
            )
        asset = position['asset']
        pnl_changes[asset] = pnl_changes.get(asset, Decimal(0)) + pnl - Decimal(position['pnl'])
        if current_mm is not None:
            maintenance += (current_mm - Decimal(position['mm'])) * converted[asset]['ask']

        rows.append({
            'symbol': position['symbol'],
            'side': position['side'],
            'asset': asset,
            'current': {
                'qty': decimal_text(original_quantity),
                'entry': decimal_text(Decimal(position['entry'])),
                'mark': decimal_text(Decimal(position['mark'])),
                'pnl': decimal_text(Decimal(position['pnl'])),
                'mm': decimal_text(Decimal(position['mm'])),
            },
            'simulated': {
                'qty': decimal_text(direction * total_size),
                'addedQty': decimal_text(added_size),
                'averageEntry': decimal_text(average_entry),
                'mark': decimal_text(mark),
                'notional': decimal_text(notional),
                'pnl': decimal_text(pnl),
                'mm': decimal_text(current_mm) if current_mm is not None else None,
                'tier': {
                    'number': tier_index + 1,
                    **tier,
                } if tier is not None else None,
                'error': error,
            },
        })
        if include_additions:
            rows[-1]['additions'] = [
                {'price': decimal_text(record['price']), 'quantity': decimal_text(record['quantity'])}
                for record in records
            ]

    dollar_change = Decimal(0)
    for asset, change in pnl_changes.items():
        quote = converted[asset]
        original_value = quote['equity'] * (quote['bid'] if quote['equity'] >= 0 else quote['ask'])
        updated_equity = quote['equity'] + change
        updated_value = updated_equity * (quote['bid'] if updated_equity >= 0 else quote['ask'])
        dollar_change += updated_value - original_value

    equity = Decimal(snapshot['account']['equity']) + dollar_change
    pnl_total = Decimal(snapshot['account']['pnl']) + dollar_change
    mm_total = None if incomplete_tier else max(Decimal(0), maintenance)

    account = _account_risk(equity, pnl_total, mm_total, bool(positions), settings)
    baseline = snapshot['account']
    return {'complete': not incomplete_tier, 'account': account, 'positions': rows, 'delta': {
        'equity': decimal_text(equity - Decimal(baseline['equity'])),
        'pnl': decimal_text(pnl_total - Decimal(baseline['pnl'])),
        'maintenanceMargin': decimal_text(mm_total - Decimal(baseline['mm'])) if mm_total is not None else None,
    }}


def _scenario_metadata(snapshot):
    return {
        'snapshotAsOf': snapshot['asOf'],
        'marketAsOf': snapshot['marketAsOf'],
        'marketPrices': snapshot['marketPrices'],
        'quoteAsOf': snapshot['quoteAsOf'],
        'referenceStatus': snapshot['referenceStatus'],
        'source': snapshot['source'],
        'valuationBasis': snapshot['valuationBasis'],
        'marketError': snapshot['marketError'],
        'settings': snapshot['riskSettings'],
    }


def calculate_scenario(snapshot, payload):
    if not isinstance(payload, dict):
        raise ValueError('试算请求必须是 JSON 对象。')
    if set(payload) - {'prices', 'additions'}:
        raise ValueError('试算请求仅支持 prices 和 additions。')
    positions = snapshot['positions']
    additions = _parse_additions(payload.get('additions', []), positions)
    prices = _scenario_prices(payload, positions, {}, additions)
    return {
        **_scenario_metadata(snapshot),
        **_evaluate(snapshot, snapshot['riskSettings'], prices, additions),
    }


def _current_market_prices(snapshot, market_quotes, now_ms):
    if not isinstance(market_quotes, dict):
        raise ScenarioUnavailable('实时标记价尚未就绪。')

    account_as_of = snapshot['asOf']
    prices = {}
    quote_times = {}
    for position in snapshot['positions']:
        symbol = position['symbol']
        if symbol in prices:
            continue
        tick = market_quotes.get(symbol)
        if not isinstance(tick, dict):
            raise ScenarioUnavailable(f'{symbol} 最新标记价尚未就绪。')

        stamp = tick.get('asOf')
        if isinstance(stamp, bool) or not isinstance(stamp, int) or stamp <= 0:
            raise ScenarioUnavailable(f'{symbol} 标记价时间无效。')
        age = now_ms - stamp
        if age < -QUOTE_MAX_LEAD_MS or age > QUOTE_MAX_AGE_MS:
            raise ScenarioUnavailable(f'{symbol} 标记价过期或时间偏差过大。')
        if stamp < account_as_of:
            raise ScenarioUnavailable(f'{symbol} 标记价早于账户样本。')

        try:
            prices[symbol] = decimal_value(tick.get('price'), f'{symbol} 标记价', positive=True)
        except ValueError as error:
            raise ScenarioUnavailable(str(error)) from None
        quote_times[symbol] = stamp

    return prices, quote_times


def _current_scenario(live, settings, market_quotes, now_ms):
    snapshot = build_scenario_snapshot(live, settings)
    if not snapshot['positions']:
        return snapshot, _evaluate(snapshot, settings, {}, [])

    try:
        prices, quote_times = _current_market_prices(snapshot, market_quotes, now_ms)
        result = _evaluate(snapshot, settings, prices, [])
        if not result['complete']:
            raise ScenarioUnavailable('最新标记价对应的风险档位无法完整估算。')
    except ScenarioUnavailable as error:
        snapshot['marketError'] = str(error)
        return snapshot, _evaluate(snapshot, settings, {}, [])

    asset_changes = {}
    positions = []
    original_positions = {_position_key(row): row for row in snapshot['positions']}
    for row in result['positions']:
        original = original_positions[_position_key(row)]
        simulated = row['simulated']
        asset_changes[row['asset']] = (
            asset_changes.get(row['asset'], Decimal(0)) +
            Decimal(simulated['pnl']) - Decimal(original['pnl'])
        )
        positions.append({
            **original,
            'qty': simulated['qty'],
            'entry': simulated['averageEntry'],
            'mark': simulated['mark'],
            'pnl': simulated['pnl'],
            'mm': simulated['mm'],
        })

    assets = {
        asset: {
            **quote,
            'equity': decimal_text(
                Decimal(quote['equity']) + asset_changes.get(asset, Decimal(0))
            ),
        }
        for asset, quote in snapshot['assets'].items()
    }
    scenario = {
        **snapshot,
        'account': {
            'equity': result['account']['equity'],
            'mm': result['account']['maintenanceMargin'],
            'pnl': result['account']['pnl'],
        },
        'assets': assets,
        'positions': positions,
        'marketAsOf': min(quote_times.values()) if quote_times else None,
        'marketPrices': {symbol: decimal_text(price) for symbol, price in prices.items()},
        'quoteAsOf': quote_times,
        'valuationBasis': 'mark-price',
    }
    return scenario, result


def build_current_scenario_snapshot(live, settings, market_quotes, now_ms):
    scenario, _ = _current_scenario(live, settings, market_quotes, now_ms)
    return scenario


def calculate_live_risk(live, settings, market_quotes, now_ms):
    try:
        snapshot, result = _current_scenario(live, settings, market_quotes, now_ms)
        return {
            **_scenario_metadata(snapshot),
            'available': True,
            'accountAsOf': snapshot['asOf'],
            'account': result['account'],
            'positions': result['positions'],
            'error': None,
        }
    except (ValueError, KeyError, TypeError, ArithmeticError) as error:
        return {
            'available': False,
            'source': 'gateway',
            'snapshotAsOf': live.get('asOf'),
            'accountAsOf': live.get('asOf'),
            'marketAsOf': None,
            'marketPrices': {},
            'quoteAsOf': {},
            'referenceStatus': (live.get('reference') or {}).get('status', {}),
            'valuationBasis': None,
            'marketError': str(error),
            'settings': settings,
            'account': None,
            'positions': [],
            'error': str(error),
        }


def _path_line(checks, field, *, configured=True):
    if not configured:
        return 'not-configured', None, None
    for index, phase, account in checks:
        if account[field] is True:
            return 'reached', index, phase
    state = 'unknown' if any(account[field] is None for _, _, account in checks) else 'not-reached'
    return state, None, None


def calculate_price_path(snapshot, payload):
    if not isinstance(payload, dict):
        raise ValueError('路径试算请求必须是 JSON 对象。')
    if set(payload) - {'steps', 'additions'}:
        raise ValueError('路径试算请求仅支持 steps 和 additions。')
    steps = payload.get('steps')
    if not isinstance(steps, list) or not steps or len(steps) > 500:
        raise ValueError('steps 必须是 1 至 500 项的数组。')

    positions = snapshot['positions']
    settings = snapshot['riskSettings']
    prices = {row['symbol']: Decimal(row['mark']) for row in positions}
    cumulative_additions = _parse_additions(payload.get('additions', []), positions)
    start = _evaluate(snapshot, settings, prices, [], include_additions=False)
    checks = [(0, 'start', start['account'])]
    initial = None
    if cumulative_additions:
        initial = _evaluate(snapshot, settings, prices, cumulative_additions, include_additions=False)
        checks.append((0, 'afterAdditions', initial['account']))

    results = []
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise ValueError(f'第 {index} 步必须是 JSON 对象。')
        if set(step) - {'label', 'prices', 'additions'} or ('label' in step and not isinstance(step['label'], str)):
            raise ValueError(f'第 {index} 步仅支持 prices、additions 和文本 label。')
        additions = _parse_additions(step.get('additions', []), positions)
        prices = _scenario_prices(step, positions, prices, additions)
        if len(cumulative_additions) + len(additions) > 1000:
            raise ValueError('累计模拟加仓不能超过 1000 笔。')
        before = None
        if additions:
            before = _evaluate(snapshot, settings, prices, cumulative_additions, include_additions=False)['account']
            checks.append((index, 'beforeAdditions', before))
            cumulative_additions.extend(additions)
        result = _evaluate(snapshot, settings, prices, cumulative_additions, include_additions=False)
        checks.append((index, 'afterAdditions' if additions else 'price', result['account']))
        results.append({
            'index': index,
            'label': step.get('label'),
            'prices': {symbol: decimal_text(price) for symbol, price in prices.items()},
            'additionsApplied': [
                {'symbol': row['symbol'], 'side': row['side'], 'price': decimal_text(row['price']),
                 'quantity': decimal_text(row['quantity'])}
                for row in additions
            ],
            'beforeAdditions': before,
            **result,
        })

    funding, first_funding, funding_phase = _path_line(
        checks, 'atFundingLine', configured=settings.get('fundingBuffer') is not None,
    )
    liquidation, first_liquidation, liquidation_phase = _path_line(checks, 'liquidationLineReached')

    return {
        **_scenario_metadata(snapshot),
        'complete': all(account['liquidationLineReached'] is not None for _, _, account in checks),
        'lineStatus': {'funding': funding, 'liquidation': liquidation},
        'firstFundingLineStep': first_funding,
        'firstFundingLinePhase': funding_phase,
        'firstLiquidationStep': first_liquidation,
        'firstLiquidationPhase': liquidation_phase,
        'start': start['account'],
        'afterInitialAdditions': initial['account'] if initial else None,
        'steps': results,
    }
