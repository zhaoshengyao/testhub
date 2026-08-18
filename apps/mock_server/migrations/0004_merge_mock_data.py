# 方案 B（Phase 4·Mock）：将旧 MockProject 数据迁移到主项目表 projects.Project
# 必须在 0003（子表 project 改指向主表）之后、0005（删除 MockProject）之前运行。
import uuid

from django.db import migrations, models
import django.db.models.deletion
from django.utils import timezone

# 旧 Mock 状态 → 主项目状态
STATUS_MAP = {
    'ACTIVE': 'active',
    'INACTIVE': 'paused',
}

# 业务子表（project 已指向主 Project，此迁移负责改写其 project_id）
SUB_MODELS = [
    'MockRoute',
    'MockLog',
]


def _gen_key(used):
    """生成不与已有/本批已分配 key 冲突的 12 位标识"""
    key = uuid.uuid4().hex[:12]
    while key in used:
        key = uuid.uuid4().hex[:12]
    used.add(key)
    return key


def forwards(apps, schema_editor):
    MockProject = apps.get_model('mock_server', 'MockProject')
    Project = apps.get_model('projects', 'Project')
    ProjectMember = apps.get_model('projects', 'ProjectMember')
    sub_models = [apps.get_model('mock_server', m) for m in SUB_MODELS]

    # project_key 全局唯一：主表已占用的 key 先收集，避免撞车
    used_keys = set(
        Project.objects.exclude(project_key__isnull=True)
        .exclude(project_key='')
        .values_list('project_key', flat=True)
    )

    id_map = {}
    for mp in MockProject.objects.all():
        # MockProject.owner 为 CASCADE 非空，必有值（数据库约束保证）
        owner = mp.owner
        key = (mp.project_key or '').strip()
        if not key or key in used_keys:
            # 旧 key 为空或与主表既有 key 冲突时重新生成（URL 契约以新 key 为准）
            key = _gen_key(used_keys)
        else:
            used_keys.add(key)

        new_p = Project.objects.create(
            name=mp.name,
            description=mp.description,
            status=STATUS_MAP.get(mp.status, 'active'),
            owner=owner,
            category='mock',
            project_key=key,
            mock_base_url=mp.base_url or '',   # 旧 base_url → 主表 mock_base_url
            cors_enabled=mp.cors_enabled,
            is_public=mp.is_public,
            created_at=mp.created_at or timezone.now(),
        )
        if owner:
            ProjectMember.objects.get_or_create(
                project=new_p, user=owner, defaults={'role': 'owner'}
            )
        for u in mp.members.all():
            if owner and u.id == owner.id:
                continue
            ProjectMember.objects.get_or_create(
                project=new_p, user=u, defaults={'role': 'tester'}
            )
        id_map[mp.id] = new_p.id

    # 业务子表 project_id 改写：按 old_id 遍历 UPDATE（不载入内存、不触发 save/信号）
    for old_id, new_id in id_map.items():
        for M in sub_models:
            M.objects.filter(project_id=old_id).update(project_id=new_id)


def backwards(apps, schema_editor):
    # ⚠️ 仅用于开发/预发环境演练：删除本批新建的主项目（category='mock'）。
    # 注意：MockRoute / MockLog 的 project_id 已改写为新主项目 id，
    # 本 reverse 无法可靠复原回旧 MockProject（id_map 已丢失），会留下孤儿数据。
    # 生产环境回滚一律走全量 mysqldump 恢复，不要依赖此 reverse_code。
    Project = apps.get_model('projects', 'Project')
    Project.objects.filter(category='mock').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('mock_server', '0003_alter_mock_project_fk'),
        ('projects', '0003_project_category_project_cors_enabled_and_more'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
        migrations.AlterField(
            model_name='mocklog',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='mock_logs', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
        migrations.AlterField(
            model_name='mockroute',
            name='project',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='mock_routes', to='projects.project', db_constraint=True, verbose_name='所属项目'),
        ),
    ]
