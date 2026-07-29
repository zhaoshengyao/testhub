"""Environment 变量加密工具"""
import base64
import logging

from cryptography.fernet import Fernet, InvalidToken

from apps.core.crypto_fields import get_field_encryption_key_bytes

logger = logging.getLogger(__name__)


class VariableCrypto:
    """基于 Fernet 的环境变量加解密器。

    加密密钥使用独立的 ``FIELD_ENCRYPTION_KEY``（与 ``SECRET_KEY`` 解耦），
    避免 ``SECRET_KEY`` 轮换或泄露导致历史密文被批量解密。
    解密失败时返回原始值并记录警告，避免阻断执行。
    """

    def __init__(self):
        self._fernet = Fernet(get_field_encryption_key_bytes())

    def encrypt(self, value: str) -> str:
        if value is None:
            return value
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, value: str) -> str:
        if value is None:
            return value
        try:
            return self._fernet.decrypt(value.encode()).decode()
        except (InvalidToken, TypeError, ValueError) as exc:
            logger.warning("变量解密失败，返回原始值: %s", exc)
            return value


def mask_secret_variables(variables):
    """序列化时对 secret 类型值脱敏。

    旧格式纯字符串会被视为 string 类型。
    """
    if not isinstance(variables, dict):
        return variables

    result = {}
    for key, item in variables.items():
        if isinstance(item, dict) and item.get('type') == 'secret':
            result[key] = {'value': '********', 'type': 'secret'}
        elif isinstance(item, dict):
            result[key] = item
        else:
            result[key] = {'value': item, 'type': 'string'}
    return result


def encrypt_secret_variables(variables, previous_variables=None):
    """反序列化时加密 secret 类型值。

    前端用 ``********`` 表示不更新该 secret 值；此时会从 ``previous_variables``
    中保留原加密值。旧格式纯字符串会被视为 string 类型。
    """
    if not isinstance(variables, dict):
        return variables

    crypto = VariableCrypto()
    previous_variables = previous_variables or {}
    result = {}
    for key, item in variables.items():
        if isinstance(item, dict) and item.get('type') == 'secret':
            raw_value = item.get('value', '')
            if raw_value == '********':
                prev = previous_variables.get(key)
                if isinstance(prev, dict) and prev.get('type') == 'secret':
                    result[key] = prev
                else:
                    result[key] = item
            else:
                result[key] = {
                    'value': crypto.encrypt(raw_value),
                    'type': 'secret',
                }
        elif isinstance(item, dict):
            result[key] = item
        else:
            result[key] = {'value': item, 'type': 'string'}
    return result
