"""独立密钥的字段级加密工具。

数据库中的敏感字段（如 AI Provider / 需求分析模型的 api_key）不应以明文存储。
加密密钥与 Django ``SECRET_KEY`` 解耦，使用独立的 ``FIELD_ENCRYPTION_KEY`` 环境变量，
避免 ``SECRET_KEY`` 轮换或泄露导致历史密文被批量解密。

对外提供：
- ``EncryptedCharField``：透明加密的 ``CharField``，写入前加密、读取后解密。
- ``encrypt_value`` / ``decrypt_value``：供数据迁移等场景复用同一密钥。
"""

import base64
import hashlib
import logging

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models

logger = logging.getLogger(__name__)


def get_field_encryption_key_bytes():
    """返回 Fernet 可用的 32 字节 url-safe 密钥（由 ``FIELD_ENCRYPTION_KEY`` 派生）。

    生产环境必须通过环境变量 ``FIELD_ENCRYPTION_KEY`` 配置；缺失即启动失败。
    测试环境（``settings.IS_TESTING``）缺失时回退到固定的测试占位密钥，
    仅用于单元测试，不接触真实数据。
    """
    raw = getattr(settings, 'FIELD_ENCRYPTION_KEY', None)
    if not raw:
        if getattr(settings, 'IS_TESTING', False):
            raw = 'test-field-encryption-key-not-for-production-xxxxxxxx'
        else:
            raise ImproperlyConfigured(
                'FIELD_ENCRYPTION_KEY 必须通过环境变量配置，生产环境禁止使用弱默认值。'
            )
    return base64.urlsafe_b64encode(hashlib.sha256(raw.encode('utf-8')).digest())


def encrypt_value(value):
    """加密字符串；空值原样返回。"""
    if value is None or value == '':
        return value
    return Fernet(get_field_encryption_key_bytes()).encrypt(value.encode('utf-8')).decode('utf-8')


def decrypt_value(value):
    """解密字符串；空值或非法密文（如迁移前明文遗留）降级返回原始值。"""
    if value is None or value == '':
        return value
    try:
        return Fernet(get_field_encryption_key_bytes()).decrypt(value.encode('utf-8')).decode('utf-8')
    except (InvalidToken, TypeError, ValueError) as exc:
        logger.warning('字段解密失败，返回原始值: %s', exc)
        return value


class EncryptedCharField(models.CharField):
    """透明加密的 ``CharField``：写入前加密、读取后解密。

    - 空值原样存储，不做加密。
    - 数据库列仍为 ``VARCHAR``/``TEXT``，但内容均为密文。
    - 读取时若密文非法（如迁移前的明文遗留），降级返回原始值，避免阻断业务。
    """

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value in (None, ''):
            return value
        return encrypt_value(value)

    def from_db_value(self, value, expression, connection):
        if value is None or value == '':
            return value
        return decrypt_value(value)
