from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_automation', '0007_alter_testcasestep_assert_type'),
    ]

    operations = [
        migrations.AddField(
            model_name='recordingevent',
            name='candidates',
            field=models.JSONField(blank=True, help_text='有序定位候选数组，格式：[{"strategy": "css", "value": "..."}, ...]，用于回放时主定位器失效的回退', null=True, verbose_name='候选定位链'),
        ),
    ]
