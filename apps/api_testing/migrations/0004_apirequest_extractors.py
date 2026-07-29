from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('api_testing', '0003_execution_context_support'),
    ]

    operations = [
        migrations.AddField(
            model_name='apirequest',
            name='extractors',
            field=models.JSONField(blank=True, default=list, verbose_name='提取规则'),
        ),
    ]
