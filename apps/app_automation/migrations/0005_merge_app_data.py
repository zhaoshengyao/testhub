# 方案 B（Phase 1·App）：将旧 AppProject 数据迁移到主项目表 projects.Project
# 必须在 0004（子表 project 改指向主表）之后、0006（删除 AppProject）之前运行。
from django.db import migrations, models
import django.db.models.deletion
from django.utils import timezone
import uuid

STATUS_MAP = {
    'NOT_STARTED': 'not_started',
    'IN_PROGRESS': 'active',
    'COMPLETED': 'completed',
}

# 业务子表（project 已指向主 Project，此迁移负责改写其 project_id）
SUB_MODELS = ['AppElement', 'AppTestSuite', 'AppTestCase', 'AppScheduledTask']


def _gen_key(Project):
    """生成全局唯一 Mock key（App 不消费，仅占位以防未来复用逻辑一致）"""
    while True:
        key = uuid.uuid4().hex[:12]
        if not Project.objects.filter(project_key=key).exists():
            return key


def forwards(apps, schema_editor):
    AppProject = apps.get_model('app_automation', 'AppProject')
    Project = apps.get_model('projects', 'Project')
    ProjectMember = apps.get_model('projects', 'ProjectMember')
    sub_models = [apps.get_model('app_automation', m) for m in SUB_MODELS]

    id_map = {}
    for ap in AppProject.objects.all():
        # AppProject.owner 为 CASCADE 非空，必有值（数据库约束保证）
        owner = ap.owner
        new_p = Project.objects.create(
            name=ap.name,
            description=ap.description,
            status=STATUS_MAP.get(ap.status, 'active'),
            owner=owner,
            category='app',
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
    # ⚠️ 仅用于开发/预发环境演练：删除本批新建的主项目（category='app'）。
    # 注意：业务子表（AppElement 等）的 project_id 已改写为新主项目 id，
    # 本 reverse 无法可靠将其复原回旧 AppProject（id_map 已丢失），会留下孤儿数据。
    # 生产环境回滚一律走全量 mysqldump 恢复，不要依赖此 reverse_code。
    Project = apps.get_model('projects', 'Project')
    Project.objects.filter(category='app').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('app_automation', '0004_alter_appelement_project_and_more'),
        ('projects', '0003_project_category_project_cors_enabled_and_more'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
        migrations.AlterField(
            model_name='appelement',
            name='project',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='app_elements', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='appscheduledtask',
            name='project',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='app_scheduled_tasks', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='apptestcase',
            name='project',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='app_test_cases', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='apptestsuite',
            name='project',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='app_test_suites', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
    ]
