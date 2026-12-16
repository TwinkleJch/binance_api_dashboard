"""读取项目根目录的本地凭据。"""

import base64
from pathlib import Path


ENV_PATH = Path(__file__).resolve().parents[1] / '.env'


class ConfigError(ValueError):
    pass


def read_settings(prefix):
    try:
        lines = ENV_PATH.read_text(encoding='utf-8-sig').splitlines()
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError):
        raise ConfigError('无法读取项目根目录的 .env，请检查文件权限和 UTF-8 编码。') from None

    settings = {}
    for number, line in enumerate(lines, 1):
        name, separator, value = line.partition('=')
        name = name.strip()
        if not name.startswith(prefix):
            continue
        if not separator or name in settings:
            raise ConfigError(f'.env 第 {number} 行格式错误或配置项重复。')
        value = value.strip()
        if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
            value = value[1:-1]
        settings[name] = value
    return settings


def decode_value(value):
    if not value.startswith('dpapi:'):
        return value
    try:
        import pywintypes
        import win32crypt
    except ImportError:
        raise ConfigError('读取加密的 .env 需要 Windows 和 pywin32。') from None
    try:
        encrypted = base64.b64decode(value[6:], validate=True)
        return win32crypt.CryptUnprotectData(encrypted, None, None, None, 1)[1].decode('utf-8')
    except (ValueError, pywintypes.error):
        raise ConfigError('无法解密 .env，请使用保存凭据的 Windows 用户或重新填写。') from None


def file_api_pair():
    settings = read_settings('BINANCE_API_')
    key = settings.get('BINANCE_API_KEY', '')
    secret = settings.get('BINANCE_API_SECRET', '')
    if not key and not secret:
        return None
    # 两项必须来自同一来源，避免不同账户的凭据混用。
    if not key or not secret:
        raise ConfigError('请在 .env 中同时填写 BINANCE_API_KEY 和 BINANCE_API_SECRET。')
    return decode_value(key), decode_value(secret)
