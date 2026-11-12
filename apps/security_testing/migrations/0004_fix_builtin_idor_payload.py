# -*- coding: utf-8 -*-
"""修正内置 IDOR 规则的 payload：单值 ``'1'`` 会让规则**静默失效**。

背景（E2E 发现）：
``api_security._idor_variants`` 会把路径数字段替换成 payload 里的候选值，
但会**跳过与原值相同的候选**（等于没换 ID，不可能发现越权）。
内置规则的 payload 若只有 ``'1'``，则对 ``/users/1`` 这类接口一个变体都生成不出来
—— 规则在规则库里显示"已启用"，实际永远不执行，用户会以为"测过了、没越权"。

改为 ``'1,999'``：``999`` 是典型的"另一个对象的 ID"，才能真正产生越权候选请求。
"""
from django.db import migrations

#: 修正后的 IDOR payload（逗号分隔的多候选值）
FIXED_PAYLOAD = '1,999'
OLD_PAYLOAD = '1'
FIXED_DESC = (
    '把 URL 路径里的数字 ID 换成其它值（payload 支持逗号分隔多个候选，如 1,999），'
    '命中（状态码 200）只代表**候选**，必须人工确认该资源是否本不该被当前身份访问；'
    '若接口对不存在的 ID 也返回 200 + 空对象，这条会误报，需结合响应体判断。'
)


def fix_idor_payload(apps, schema_editor):
    Rule = apps.get_model('security_testing', 'ApiSecurityRule')
    # 只动"内置 + idor + payload 恰为旧值"的那一条，避免波及用户自定义规则
    Rule.objects.filter(
        is_builtin=True, category='idor', payload_template=OLD_PAYLOAD,
    ).update(payload_template=FIXED_PAYLOAD, description=FIXED_DESC)


def revert_idor_payload(apps, schema_editor):
    Rule = apps.get_model('security_testing', 'ApiSecurityRule')
    Rule.objects.filter(
        is_builtin=True, category='idor', payload_template=FIXED_PAYLOAD,
    ).update(payload_template=OLD_PAYLOAD)


class Migration(migrations.Migration):

    dependencies = [
        ('security_testing', '0003_apisecurityrule_severity_and_seed'),
    ]

    operations = [
        migrations.RunPython(fix_idor_payload, revert_idor_payload),
    ]
