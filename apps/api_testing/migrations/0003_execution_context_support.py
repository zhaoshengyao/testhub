from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('api_testing', '0002_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='requesthistory',
            name='extracted_variables',
            field=models.JSONField(blank=True, default=dict, verbose_name='提取变量'),
        ),
        migrations.AddField(
            model_name='requesthistory',
            name='extractor_results',
            field=models.JSONField(blank=True, default=list, verbose_name='提取结果'),
        ),
        migrations.AddField(
            model_name='requesthistory',
            name='resolved_variables',
            field=models.JSONField(blank=True, default=dict, verbose_name='解析变量'),
        ),
        migrations.AddField(
            model_name='testexecution',
            name='context_snapshot',
            field=models.JSONField(blank=True, default=dict, verbose_name='上下文快照'),
        ),
        migrations.AddField(
            model_name='testsuite',
            name='continue_on_failure',
            field=models.BooleanField(default=False, verbose_name='失败后继续执行'),
        ),
        migrations.AddField(
            model_name='testsuiterequest',
            name='extractors',
            field=models.JSONField(blank=True, default=list, verbose_name='响应提取规则'),
        ),
    ]
