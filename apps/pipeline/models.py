"""AI 测试流水线模型"""

import uuid
from django.db import models
from django.conf import settings


class PipelineRun(models.Model):
    """流水线运行记录"""

    STATUS_CHOICES = [
        ('created', '已创建'),
        ('queued', '已入队'),  # retry 原子占位：条件更新后置此态，worker 领取后才推进
        ('analyzing', '需求分析中'),
        ('writing_cases', '写入用例中'),
        ('browser_exploring', '浏览器探索中'),
        ('generating_ui_cases', '生成 UI 自动化用例中'),  # Stage 3.5，仍在使用
        ('api_analyzing', '接口分析中'),
        ('reviewing', '评审中'),
        ('completed', '已完成'),
        ('failed', '失败'),
        # 以下旧状态已弃用（第一批编排改造后不再产生），保留供历史记录展示
        ('api_scanning', '接口扫描中'),
        ('api_importing', '接口入库中'),
    ]

    # mark_zombie_runs 判据用（与 STATUS_CHOICES 保持同步）。
    # 流水线与 perf/security 不同：它有多个运行中状态，僵尸判定要覆盖全部；
    # created/queued 属于「尚未开跑」，走 pending 判据（queued 长时间未被领取）。
    STATUS_RUNNING = (
        'analyzing', 'writing_cases', 'browser_exploring',
        'generating_ui_cases', 'api_analyzing', 'reviewing',
    )
    STATUS_PENDING = 'queued'
    STATUS_FAILED = 'failed'

    SOURCE_CHOICES = [
        ('text', '文本需求'),
        # 原「原型识别」：本质是用真实浏览器打开 URL 读页面内容当需求，
        # 没有原型文件时直接填测试环境地址同样可用，故文案改为「页面识别」。
        ('ai_recognition', '页面识别（原型/测试地址）'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField('流水线名称', max_length=200)
    project = models.ForeignKey(
        'projects.Project',
        on_delete=models.CASCADE,
        verbose_name='项目',
        help_text='所属项目',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        verbose_name='创建人',
    )
    source = models.CharField(
        '需求来源',
        max_length=20,
        choices=SOURCE_CHOICES,
        default='text',
    )
    input_config = models.JSONField(
        '输入配置',
        default=dict,
        help_text='流水线输入参数（需求文本/原型URL/AI指令等）',
    )
    status = models.CharField(
        '状态',
        max_length=20,
        choices=STATUS_CHOICES,
        default='created',
    )
    current_stage = models.CharField(
        '当前阶段描述',
        max_length=100,
        blank=True,
        default='',
    )
    progress = models.IntegerField(
        '进度',
        default=0,
        help_text='0-100，表示流水线执行进度',
    )
    artifacts = models.JSONField(
        '产物引用',
        default=dict,
        help_text='记录各阶段产物的ID（需求任务ID/用例ID列表/评审ID）',
    )
    error_message = models.TextField(
        '错误信息',
        blank=True,
        default='',
    )
    options = models.JSONField(
        '选项',
        default=dict,
        help_text='流水线运行选项（auto_review等）',
    )
    stage_logs = models.JSONField(
        '阶段日志',
        default=list,
        blank=True,
        help_text='运行实时日志，每条结构 {ts, level, msg}；level ∈ info|success|error',
    )
    created_at = models.DateTimeField('创建时间', auto_now_add=True)
    started_at = models.DateTimeField('开始时间', null=True, blank=True)
    completed_at = models.DateTimeField('完成时间', null=True, blank=True)
    last_heartbeat = models.DateTimeField(
        '心跳时间',
        null=True,
        blank=True,
        db_index=True,
        help_text='worker 在阶段边界刷新；超过阈值无心跳由 mark_zombie_runs 判为僵尸',
    )

    class Meta:
        verbose_name = '流水线运行'
        verbose_name_plural = '流水线运行'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} [{self.status}]'
