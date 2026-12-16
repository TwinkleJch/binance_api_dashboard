"""校验和保存本机风险设置。"""

import json
import os
import tempfile
import threading
from decimal import Decimal
from pathlib import Path

from .amounts import decimal_value


CENT = Decimal('0.01')
MAX_SETTINGS_AMOUNT = Decimal('90071992547409.91')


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
