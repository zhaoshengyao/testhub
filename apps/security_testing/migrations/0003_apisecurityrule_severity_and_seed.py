# -*- coding: utf-8 -*-
"""S4 接口安全：``ApiSecurityRule.severity`` 字段 + 内置规则种子（方案 §5.6 / §5.8）。

两条约定：
1. **字段是 additive 的**（默认 medium），存量规则不受影响；
2. 种子数据用 ``update_or_create`` 落地，**幂等** —— 重跑迁移不会产生重复规则，
   也不会覆盖用户对内置规则 ``is_active`` 的改动之外的字段（这里显式传
   defaults 刷新内容，以便规则库升级时同步 payload/matcher）。
"""
from django.db import migrations, models


#: 内置规则（7 类别 / 10 条）。
#: ⚠️ payload 一律是**只读探测**语义：`' OR '1'='1` / `<script>alert(1)</script>` /
#: `../../../../etc/passwd` / `; id` 都不会写数据。唯一标 dangerous 的是 cmdi ——
#: 命令行元字符进到目标系统后，是否安全取决于**目标自身的实现**（可能被拼进
#: `rm -rf $input` 这类语句里），因此必须显式放行才允许执行。
BUILTIN_RULES = [
    {
        'category': 'sqli',
        'name': "SQL 注入 · 单引号闭合恒真（' OR '1'='1）",
        'description': '在参数/请求体注入恒真条件，观察响应中是否出现数据库报错特征。'
                       '判定使用类别内置规则（数据库报错回显特征词）。',
        'payload_template': "' OR '1'='1",
        'matcher': {},
        'risk_level': 'safe',
        'severity': 'high',
    },
    {
        'category': 'sqli',
        'name': "SQL 注入 · 单引号破坏语法（'）",
        'description': '仅注入一个单引号，最小成本触发 SQL 语法错误回显。',
        'payload_template': "'",
        'matcher': {},
        'risk_level': 'safe',
        'severity': 'high',
    },
    {
        'category': 'xss',
        'name': '反射型 XSS · script 标签回显',
        'description': '注入 script 标签，若原样出现在响应体中说明输出未转义（反射型 XSS）。',
        'payload_template': '<script>alert(1)</script>',
        'matcher': {'type': 'regex', 'expr': r'<script>\s*alert\(1\)\s*</script>', 'expect': True},
        'risk_level': 'safe',
        'severity': 'medium',
    },
    {
        'category': 'path_traversal',
        'name': '路径穿越 · 读取 /etc/passwd',
        'description': '注入多级上级目录，若响应含 passwd 文件特征行说明可任意读文件。',
        'payload_template': '../../../../etc/passwd',
        'matcher': {'type': 'regex', 'expr': r'root:x:0:0:', 'expect': True},
        'risk_level': 'safe',
        'severity': 'high',
    },
    {
        'category': 'path_traversal',
        'name': '路径穿越 · 读取 Windows win.ini',
        'description': 'Windows 目标上的等价探测，特征为 win.ini 的 [fonts] 段。',
        'payload_template': r'..\..\..\..\windows\win.ini',
        'matcher': {'type': 'regex', 'expr': r'\[fonts\]', 'expect': True},
        'risk_level': 'safe',
        'severity': 'high',
    },
    {
        'category': 'cmdi',
        'name': '命令注入 · 分号追加 id（需放行危险规则）',
        'description': '注入 shell 元字符并追加只读命令 id，通过回显判断命令是否被拼接执行。'
                       '⚠️ 标记为危险规则：payload 本身只读，但是否安全取决于目标系统的实现'
                       '（输入可能被拼进具有副作用的整条命令中），需显式勾选"允许危险规则"才会执行。',
        'payload_template': '; id',
        'matcher': {'type': 'regex', 'expr': r'uid=\d+\([a-z0-9_-]+\)', 'expect': True},
        'risk_level': 'dangerous',
        'severity': 'critical',
    },
    {
        'category': 'idor',
        'name': '越权访问 IDOR · 替换路径中的资源 ID',
        'description': '把 URL 路径里的数字 ID 换成其它值，命中（状态码 200）只代表**候选**，'
                       '必须人工确认该资源是否本不该被当前身份访问。',
        'payload_template': '1',
        'matcher': {'type': 'status', 'expr': '200', 'expect': True},
        'risk_level': 'safe',
        'severity': 'low',
    },
    {
        'category': 'unauth',
        'name': '未授权访问 · 剥离凭证请求头',
        'description': '去掉 Authorization / Cookie / token 等凭证头后重放请求，'
                       '若仍返回 2xx 且响应体非空，说明该接口未鉴权。'
                       '判定使用类别内置规则。',
        'payload_template': '',
        'matcher': {},
        'risk_level': 'safe',
        'severity': 'high',
    },
    {
        'category': 'sensitive_leak',
        'name': '敏感信息泄露 · 私钥内容',
        'description': '不注入，仅检查响应体中是否直接暴露私钥材料。',
        'payload_template': '',
        'matcher': {'type': 'regex', 'expr': r'-----BEGIN [A-Z ]*PRIVATE KEY-----', 'expect': True},
        'risk_level': 'safe',
        'severity': 'high',
    },
    {
        'category': 'sensitive_leak',
        'name': '敏感信息泄露 · 异常堆栈回显',
        'description': '不注入，仅检查响应体是否返回服务端异常堆栈（泄露内部路径与实现细节）。',
        'payload_template': '',
        'matcher': {'type': 'regex', 'expr': r'Traceback \(most recent call last\)', 'expect': True},
        'risk_level': 'safe',
        'severity': 'medium',
    },
]


def seed_builtin_rules(apps, schema_editor):
    ApiSecurityRule = apps.get_model('security_testing', 'ApiSecurityRule')
    for spec in BUILTIN_RULES:
        ApiSecurityRule.objects.update_or_create(
            category=spec['category'],
            name=spec['name'],
            project=None,
            is_builtin=True,
            defaults={
                'description': spec['description'],
                'payload_template': spec['payload_template'],
                'matcher': spec['matcher'],
                'risk_level': spec['risk_level'],
                'severity': spec['severity'],
                'is_active': True,
            },
        )


def unseed_builtin_rules(apps, schema_editor):
    ApiSecurityRule = apps.get_model('security_testing', 'ApiSecurityRule')
    ApiSecurityRule.objects.filter(
        is_builtin=True, project=None,
        name__in=[spec['name'] for spec in BUILTIN_RULES],
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('security_testing', '0002_scanrun_last_heartbeat'),
    ]

    operations = [
        migrations.AddField(
            model_name='apisecurityrule',
            name='severity',
            field=models.CharField(
                choices=[
                    ('critical', '严重'), ('high', '高危'), ('medium', '中危'),
                    ('low', '低危'), ('info', '提示'),
                ],
                default='medium', max_length=16, verbose_name='严重度',
            ),
        ),
        migrations.RunPython(seed_builtin_rules, unseed_builtin_rules),
    ]
