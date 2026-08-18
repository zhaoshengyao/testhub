# 方案 B（Phase 4·Mock）：数据迁移完成后删除旧 MockProject 模型（表 mock_projects）
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('mock_server', '0004_merge_mock_data'),
    ]

    operations = [
        migrations.DeleteModel(
            name='MockProject',
        ),
    ]
