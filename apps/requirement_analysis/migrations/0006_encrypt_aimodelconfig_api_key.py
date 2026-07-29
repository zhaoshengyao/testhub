"""将历史明文存储的 api_key 加密落库（幂等）。

此前 api_key 为明文 CharField；改为 EncryptedCharField 后，新写入会自动加密，
但已存在的明文行需在本迁移中显式加密。对已是密文的行（可成功解密）跳过，
避免重复加密。空值不处理。
"""

from django.db import migrations

from apps.core.crypto_fields import encrypt_value, get_field_encryption_key_bytes
from cryptography.fernet import Fernet, InvalidToken


def encrypt_existing_api_keys(apps, schema_editor):
    Model = apps.get_model('requirement_analysis', 'AIModelConfig')
    fernet = Fernet(get_field_encryption_key_bytes())
    for pk, raw in Model.objects.values_list('id', 'api_key'):
        if not raw:
            continue
        try:
            fernet.decrypt(raw.encode())  # 已是密文，跳过
            continue
        except (InvalidToken, TypeError, ValueError):
            pass
        Model.objects.filter(id=pk).update(api_key=encrypt_value(raw))


def reverse_noop(apps, schema_editor):
    # 解密回明文需保留密钥且不可逆安全，故反向迁移设为空操作。
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('requirement_analysis', '0005_alter_aimodelconfig_api_key'),
    ]

    operations = [
        migrations.RunPython(encrypt_existing_api_keys, reverse_noop),
    ]
