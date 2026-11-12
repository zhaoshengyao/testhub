from django.db import models
from django.utils import timezone
import uuid
from apps.users.models import User

class Project(models.Model):
    """项目模型（方案 B 统一后，作为所有测试类型的唯一项目源）"""
    CATEGORY_CHOICES = [
        ('core', '通用'),
        ('api', '接口测试'),
        ('ui', 'UI自动化'),
        ('app', 'APP自动化'),
        ('mock', 'Mock服务'),
    ]

    STATUS_CHOICES = [
        ('not_started', '未开始'),
        ('active', '进行中'),
        ('paused', '暂停'),
        ('completed', '已完成'),
        ('archived', '已归档'),
    ]

    name = models.CharField(max_length=200, verbose_name='项目名称')
    description = models.TextField(blank=True, verbose_name='项目描述')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='active', verbose_name='状态')
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='owned_projects', verbose_name='负责人')
    members = models.ManyToManyField(User, through='ProjectMember', related_name='joined_projects', verbose_name='成员')
    created_at = models.DateTimeField(default=timezone.now, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    # ===== 方案 B：吸收各测试类型项目的独有配置（全部可空，不影响既有 11 处引用）=====
    category = models.CharField(
        max_length=10, choices=CATEGORY_CHOICES, default='core', verbose_name='项目分类',
        help_text='core=用例/缺陷/报告/AI 等原有主项目；api/ui/app/mock 为对应测试类型',
    )
    start_date = models.DateField(null=True, blank=True, verbose_name='开始日期')
    end_date = models.DateField(null=True, blank=True, verbose_name='结束日期')

    # 仅接口项目用
    project_type = models.CharField(
        max_length=20, choices=[('HTTP', 'HTTP'), ('WEBSOCKET', 'WebSocket')],
        null=True, blank=True, verbose_name='接口类型',
    )

    # 仅 UI 项目用
    ui_base_url = models.URLField(null=True, blank=True, verbose_name='UI基础URL')

    # 仅 Mock 项目用（URL 契约硬约束，project_key 全局唯一）
    project_key = models.CharField(
        max_length=64, unique=True, null=True, blank=True, verbose_name='Mock项目标识',
        help_text='仅 category=mock 时有效；用于 /mock/<project_key>/ 对外 URL',
    )
    mock_base_url = models.CharField(
        max_length=500, blank=True, default='', verbose_name='Mock转发URL',
        help_text='仅 category=mock 时有效；未匹配路由的转发地址',
    )
    cors_enabled = models.BooleanField(
        default=True, verbose_name='允许CORS', help_text='仅 category=mock 时有效',
    )
    is_public = models.BooleanField(
        default=True, verbose_name='公开访问', help_text='仅 category=mock 时有效；true=允许匿名访问',
    )

    def __str__(self):
        return self.name

    def generate_project_key(self):
        """生成全局唯一的 Mock 项目标识（仅 category='mock' 有意义）"""
        if self.category != 'mock':
            return None
        key = uuid.uuid4().hex[:12]
        while Project.objects.filter(project_key=key).exists():
            key = uuid.uuid4().hex[:12]
        return key

    def save(self, *args, **kwargs):
        if self.category == 'mock' and not self.project_key:
            self.project_key = self.generate_project_key()
        super().save(*args, **kwargs)

    class Meta:
        db_table = 'projects'
        verbose_name = '项目'
        verbose_name_plural = '项目'
        ordering = ['-created_at']

class ProjectMember(models.Model):
    """项目成员"""
    ROLE_CHOICES = [
        ('owner', '负责人'),
        ('admin', '管理员'),
        ('developer', '开发者'),
        ('tester', '测试者'),
        ('viewer', '观察者'),
    ]

    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='tester', verbose_name='角色')
    joined_at = models.DateTimeField(default=timezone.now, verbose_name='加入时间')

    class Meta:
        db_table = 'project_members'
        unique_together = ['project', 'user']
        verbose_name = '项目成员'
        verbose_name_plural = '项目成员'

class ProjectEnvironment(models.Model):
    """项目环境"""
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='environments')
    name = models.CharField(max_length=100, verbose_name='环境名称')
    base_url = models.URLField(verbose_name='基础URL')
    description = models.TextField(blank=True, verbose_name='环境描述')
    variables = models.JSONField(default=dict, verbose_name='环境变量')
    is_default = models.BooleanField(default=False, verbose_name='是否默认')
    # S4 接口安全测试的生产环境硬拦截判据（方案 §5.2）。
    # ⚠️ keyword 启发式（prod/生产/线上）不可靠，必须有显式字段。
    is_production = models.BooleanField(default=False, verbose_name='是否生产环境')
    created_at = models.DateTimeField(default=timezone.now, verbose_name='创建时间')

    class Meta:
        db_table = 'project_environments'
        verbose_name = '项目环境'
        verbose_name_plural = '项目环境'
