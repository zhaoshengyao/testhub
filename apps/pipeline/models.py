"""AI 测试流水线模型"""

import uuid
from django.db import models
from django.conf import settings


class PipelineRun(models.Model):
    """流水线运行记录"""

    STATUS_CHOICES = [
        ('created', '已创建'),
        ('analyzing', '需求分析中'),
        ('writing_cases', '写入用例中'),
        ('browser_exploring', '浏览器探索中'),
        ('api_analyzing', '接口分析中'),
        ('reviewing', '评审中'),
        ('completed', '已完成'),
        ('failed', '失败'),
        # 以下旧状态已弃用（第一批编排改造后不再产生），保留供历史记录展示
        ('generating_ui_cases', '生成 UI 自动化用例中'),
        ('api_scanning', '接口扫描中'),
        ('api_importing', '接口入库中'),
    ]

    SOURCE_CHOICES = [
        ('text', '文本需求'),
        ('ai_recognition', '原型识别'),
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

    class Meta:
        verbose_name = '流水线运行'
        verbose_name_plural = '流水线运行'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} [{self.status}]'
