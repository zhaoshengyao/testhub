# 方案 B（Phase 2·Api）：将旧 ApiProject 数据迁移到主项目表 projects.Project
# 必须在 0008（子表 project 改指向主表）之后、0010（删除 ApiProject）之前运行。
from django.db import migrations, models
import django.db.models.deletion
from django.utils import timezone

STATUS_MAP = {
    'NOT_STARTED': 'not_started',
    'IN_PROGRESS': 'active',
    'COMPLETED': 'completed',
}

# 业务子表（project 已指向主 Project，此迁移负责改写其 project_id）
SUB_MODELS = ['ApiCollection', 'Environment', 'TestSuite']


def forwards(apps, schema_editor):
    ApiProject = apps.get_model('api_testing', 'ApiProject')
    Project = apps.get_model('projects', 'Project')
    ProjectMember = apps.get_model('projects', 'ProjectMember')
    sub_models = [apps.get_model('api_testing', m) for m in SUB_MODELS]

    id_map = {}
    for ap in ApiProject.objects.all():
        # ApiProject.owner 为 CASCADE 非空，必有值（数据库约束保证）
        owner = ap.owner
        new_p = Project.objects.create(
            name=ap.name,
            description=ap.description,
            status=STATUS_MAP.get(ap.status, 'active'),
            owner=owner,
            category='api',
            project_type=ap.project_type,  # HTTP / WEBSOCKET，主表已含该字段
            start_date=ap.start_date,
            end_date=ap.end_date,
            created_at=ap.created_at or timezone.now(),
        )
        if owner:
            ProjectMember.objects.get_or_create(
                project=new_p, user=owner, defaults={'role': 'owner'}
            )
        for u in ap.members.all():
            if owner and u.id == owner.id:
                continue
            ProjectMember.objects.get_or_create(
                project=new_p, user=u, defaults={'role': 'tester'}
            )
        id_map[ap.id] = new_p.id

    # 业务子表 project_id 改写：按 old_id 遍历 UPDATE（不载入内存、不触发 save/信号）
    for old_id, new_id in id_map.items():
        for M in sub_models:
            M.objects.filter(project_id=old_id).update(project_id=new_id)


def backwards(apps, schema_editor):
    # ⚠️ 仅用于开发/预发环境演练：删除本批新建的主项目（category='api'）。
    # 注意：业务子表（ApiCollection 等）的 project_id 已改写为新主项目 id，
    # 本 reverse 无法可靠将其复原回旧 ApiProject（id_map 已丢失），会留下孤儿数据。
    # 生产环境回滚一律走全量 mysqldump 恢复，不要依赖此 reverse_code。
    Project = apps.get_model('projects', 'Project')
    Project.objects.filter(category='api').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('api_testing', '0008_alter_api_project_fk'),
        ('projects', '0003_project_category_project_cors_enabled_and_more'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
        migrations.AlterField(
            model_name='apicollection',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='api_collections', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='environment',
            name='project',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='api_environments', to='projects.project', db_constraint=True, verbose_name='关联项目'),
        ),
        migrations.AlterField(
            model_name='testsuite',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='api_test_suites', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
    ]
