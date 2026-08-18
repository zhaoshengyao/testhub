# 方案 B（Phase 3·Ui）：数据迁移完成后删除旧 UiProject 模型（表 ui_projects）
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('ui_automation', '0011_merge_ui_data'),
    ]

    operations = [
        migrations.DeleteModel(
            name='UiProject',
        ),
    ]
