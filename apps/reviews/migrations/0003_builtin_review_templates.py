# 内置评审模板：全局可见，不绑定项目与创建人
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


BUILTIN_TEMPLATES = [
    {
        'name': '通用功能测试评审模板',
        'description': '适用于需求功能用例的常规评审，覆盖完整性、可执行性与可追溯性。',
        'checklist': [
            '用例标题清晰、语义唯一，能直接看出测试点',
            '前置条件、测试数据和环境要求描述完整',
            '操作步骤具体、顺序正确，他人可直接复现',
            '预期结果明确可验证，无模糊表述',
            '覆盖正常流程、异常流程和边界场景',
            '优先级与功能风险、影响范围匹配',
            '关联需求或用户故事，可追溯到验收标准',
        ],
    },
    {
        'name': '接口（API）测试评审模板',
        'description': '适用于接口用例评审，关注请求契约、参数覆盖与响应断言。',
        'checklist': [
            '请求方法、路径、鉴权方式与接口文档一致',
            '必填参数、参数类型和取值约束已覆盖',
            '包含正常入参、边界值与非法入参场景',
            '断言覆盖状态码及关键响应字段，而非仅判断 200',
            '错误码与错误信息符合接口契约',
            '考虑幂等性、并发和超时场景',
            '测试数据可隔离、执行后可清理',
        ],
    },
    {
        'name': 'AI 生成用例评审模板',
        'description': '适用于智能测试用例生成结果的评审，重点检查需求保真度与可执行性。',
        'checklist': [
            '用例依据需求原文生成，无臆造功能点',
            '覆盖需求中的主流程、分支和异常规则',
            '业务语义准确，步骤描述可直接执行',
            '预期结果与需求规则、验收标准一致',
            '无重复或高度冗余的用例',
            '未将账号、密钥等敏感信息写入用例',
            'AI 遗漏的场景已人工补充或说明',
        ],
    },
    {
        'name': 'UI 自动化用例评审模板',
        'description': '适用于 UI 自动化脚本用例评审，关注定位稳定性与可维护性。',
        'checklist': [
            '元素定位优先使用稳定属性，避免易变文案和深层路径',
            '使用显式等待，未依赖固定 sleep',
            '断言覆盖关键页面状态和业务数据',
            '测试数据执行前准备、执行后还原',
            '元素或页面改版后易于维护',
            '失败时可获取截图、日志等定位信息',
            '考虑不同浏览器或分辨率下的兼容性',
        ],
    },
    {
        'name': '性能与安全测试评审模板',
        'description': '适用于性能压测与安全测试场景的用例评审，关注指标可量化与风险控制。',
        'checklist': [
            '并发用户数、加压策略和测试时长明确',
            '响应时间、TPS、错误率等门槛可量化',
            '监控指标与瓶颈定位手段完备',
            '覆盖鉴权、越权和敏感信息泄露场景',
            '注入、扫描类用例的测试边界和授权范围明确',
            '敏感数据已脱敏，测试账号权限受控',
            '压测后有资源释放和环境恢复方案',
        ],
    },
]


def seed_builtin_templates(apps, schema_editor):
    ReviewTemplate = apps.get_model('reviews', 'ReviewTemplate')
    for item in BUILTIN_TEMPLATES:
        ReviewTemplate.objects.get_or_create(
            name=item['name'],
            is_builtin=True,
            defaults={
                'description': item['description'],
                'checklist': item['checklist'],
                'is_active': True,
            },
        )


def unseed_builtin_templates(apps, schema_editor):
    ReviewTemplate = apps.get_model('reviews', 'ReviewTemplate')
    ReviewTemplate.objects.filter(
        is_builtin=True,
        name__in=[item['name'] for item in BUILTIN_TEMPLATES],
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('reviews', '0002_initial'),
    ]

    operations = [
        migrations.AlterField(
            model_name='reviewtemplate',
            name='creator',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL, verbose_name='创建人'),
        ),
        migrations.AddField(
            model_name='reviewtemplate',
            name='is_builtin',
            field=models.BooleanField(default=False, verbose_name='系统内置'),
        ),
        migrations.RunPython(seed_builtin_templates, unseed_builtin_templates),
    ]
