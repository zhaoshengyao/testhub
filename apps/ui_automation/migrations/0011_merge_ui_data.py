# 方案 B（Phase 3·Ui）：将旧 UiProject 数据迁移到主项目表 projects.Project
# 必须在 0010（子表 project 改指向主表）之后、0012（删除 UiProject）之前运行。
from django.db import migrations, models
import django.db.models.deletion
from django.utils import timezone

STATUS_MAP = {
    'NOT_STARTED': 'not_started',
    'IN_PROGRESS': 'active',
    'COMPLETED': 'completed',
}

# 业务子表（project 已指向主 Project，此迁移负责改写其 project_id）
SUB_MODELS = [
    'ElementGroup',
    'Element',
    'TestScript',
    'PageObject',
    'TestSuite',
    'TestExecution',
    'TestCase',
    'RecordingSession',
    'TestCaseExecution',
    'UiScheduledTask',
    'AICase',
    'AIExecutionRecord',
]


def forwards(apps, schema_editor):
    UiProject = apps.get_model('ui_automation', 'UiProject')
    Project = apps.get_model('projects', 'Project')
    ProjectMember = apps.get_model('projects', 'ProjectMember')
    sub_models = [apps.get_model('ui_automation', m) for m in SUB_MODELS]

    id_map = {}
    for up in UiProject.objects.all():
        # UiProject.owner 为 CASCADE 非空，必有值（数据库约束保证）
        owner = up.owner
        new_p = Project.objects.create(
            name=up.name,
            description=up.description,
            status=STATUS_MAP.get(up.status, 'active'),
            owner=owner,
            category='ui',
            ui_base_url=up.base_url or '',  # 旧 base_url → 主表 ui_base_url
            start_date=up.start_date,
            end_date=up.end_date,
            created_at=up.created_at or timezone.now(),
        )
        if owner:
            ProjectMember.objects.get_or_create(
                project=new_p, user=owner, defaults={'role': 'owner'}
            )
        for u in up.members.all():
            if owner and u.id == owner.id:
                continue
            ProjectMember.objects.get_or_create(
                project=new_p, user=u, defaults={'role': 'tester'}
            )
        id_map[up.id] = new_p.id

    # 业务子表 project_id 改写：按 old_id 遍历 UPDATE（不载入内存、不触发 save/信号）
    for old_id, new_id in id_map.items():
        for M in sub_models:
            M.objects.filter(project_id=old_id).update(project_id=new_id)

    # 清理孤儿：真实库 ui_projects 为空，但 ui_ai_cases 可能存在 project_id 指向已不存在
    # 旧 ui_projects 的孤儿行；该列可空，置 NULL 以免补外键约束时触发 1452。
    new_ids = set(id_map.values())
    AICase = apps.get_model('ui_automation', 'AICase')
    AICase.objects.filter(project_id__isnull=False).exclude(project_id__in=new_ids).update(project_id=None)


def backwards(apps, schema_editor):
    # ⚠️ 仅用于开发/预发环境演练：删除本批新建的主项目（category='ui'）。
    # 注意：业务子表（Element / TestCase 等）的 project_id 已改写为新主项目 id，
    # 本 reverse 无法可靠将其复原回旧 UiProject（id_map 已丢失），会留下孤儿数据。
    # 生产环境回滚一律走全量 mysqldump 恢复，不要依赖此 reverse_code。
    Project = apps.get_model('projects', 'Project')
    Project.objects.filter(category='ui').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('ui_automation', '0010_alter_ui_project_fk'),
        ('projects', '0003_project_category_project_cors_enabled_and_more'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
        migrations.AlterField(
            model_name='aicase',
            name='project',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='ui_ai_cases', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='aiexecutionrecord',
            name='project',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='ui_ai_execution_records', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='element',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_elements', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='elementgroup',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_element_groups', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='pageobject',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_page_objects', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='recordingsession',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_recording_sessions', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='testcase',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_test_cases', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='testcaseexecution',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_test_case_executions', to='projects.project', db_constraint=True, verbose_name='项目'),
        ),
        migrations.AlterField(
            model_name='testexecution',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_executions', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='testscript',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_test_scripts', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='testsuite',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_test_suites', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='uischeduledtask',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_scheduled_tasks', to='projects.project', db_constraint=True, verbose_name='关联项目'),
        ),
    ]
