from django.db import migrations

# 方案 B（Phase 2·Api）：在 0009 数据迁移完成、子表 project_id 改写完毕后，删除旧 ApiProject 模型。
class Migration(migrations.Migration):

    dependencies = [
        ('api_testing', '0009_merge_api_data'),
    ]

    operations = [
        migrations.DeleteModel(
            name='ApiProject',
        ),
    ]
