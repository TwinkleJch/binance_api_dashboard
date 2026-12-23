"""校验和保存本机风险设置。"""

import json
import os
import tempfile
import threading
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from .amounts import decimal_value


CENT = Decimal('0.01')
MAX_SETTINGS_AMOUNT = Decimal('90071992547409.91')


def validate_cash_flows(entries):
    if not isinstance(entries, list) or len(entries) > 10_000:
        raise ValueError('出入金记录格式无效。')

    normalized = []
    net = Decimal(0)
    identifiers = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {'id', 'occurredAt', 'direction', 'amount'}:
            raise ValueError('出入金记录格式无效。')
        identifier = entry['id']
        occurred_at = entry['occurredAt']
        direction = entry['direction']
        if not isinstance(identifier, str) or not identifier or len(identifier) > 80 or identifier in identifiers:
            raise ValueError('出入金记录编号无效。')
        if not isinstance(occurred_at, str) or len(occurred_at) > 40:
            raise ValueError('出入金时间无效。')
        try:
            datetime.fromisoformat(occurred_at)
        except ValueError as error:
            raise ValueError('出入金时间无效。') from error
        if direction not in ('deposit', 'withdrawal'):
            raise ValueError('出入金类型无效。')
        amount = decimal_value(entry['amount'], '出入金金额', positive=True)
        if amount > MAX_SETTINGS_AMOUNT:
            raise ValueError('出入金金额超出可保存范围。')
        cents = amount.quantize(CENT)
        if amount != cents:
            raise ValueError('出入金金额最多保留两位小数。')
        amount_text = format(cents, '.2f')
        identifiers.add(identifier)
        normalized.append({
            'id': identifier,
            'occurredAt': occurred_at,
            'direction': direction,
            'amount': amount_text,
        })
        net += cents if direction == 'deposit' else -cents

    normalized.sort(key=lambda row: (row['occurredAt'], row['id']), reverse=True)
    initial = format(net, '.2f') if net > 0 else None
    return normalized, initial, format(net, '.2f')


def validate_risk_settings(payload):
    if not isinstance(payload, dict):
        raise ValueError('设置必须是 JSON 对象。')
    unknown = set(payload) - {'initialBuffer', 'fundingBuffer', 'cashFlows'}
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

    if 'cashFlows' in payload:
        entries, initial, net = validate_cash_flows(payload['cashFlows'])
        result['cashFlows'] = entries
        result['netCashFlow'] = net
        result['initialBuffer'] = initial
    elif 'cashFlows' in result:
        result['cashFlows'] = []

    initial = result['initialBuffer']
    funding = result['fundingBuffer']
    if (not payload.get('cashFlows') and initial is not None and funding is not None
            and Decimal(funding) >= Decimal(initial)):
        raise ValueError('入金线必须低于起始缓冲。')
    return result


class RiskSettingsStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else None
        self.lock = threading.RLock()
        self.settings = {'initialBuffer': None, 'fundingBuffer': None, 'cashFlows': [], 'netCashFlow': '0.00'}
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
                **({'cashFlows': payload['cashFlows']} if 'cashFlows' in payload else {}),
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
            raise ValueError('请提供出入金记录或风险设置。')
        with self.lock:
            if if_unsaved and self.saved:
                return self.read()
            stored_settings = {key: value for key, value in self.settings.items() if key != 'netCashFlow'}
            if not stored_settings.get('cashFlows') and 'cashFlows' not in payload:
                stored_settings.pop('cashFlows', None)
            settings = validate_risk_settings({**stored_settings, **payload})
            return self._save(settings, updated_at)

    def add_cash_flow(self, entry, updated_at):
        with self.lock:
            entries = [*self.settings.get('cashFlows', []), entry]
            settings = validate_risk_settings({
                'initialBuffer': self.settings.get('initialBuffer'),
                'fundingBuffer': self.settings.get('fundingBuffer'),
                'cashFlows': entries,
            })
            return self._save(settings, updated_at)

    def _save(self, settings, updated_at):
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
