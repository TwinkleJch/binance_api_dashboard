"""风险金额的十进制校验与文本格式。"""

from decimal import Decimal, InvalidOperation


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
