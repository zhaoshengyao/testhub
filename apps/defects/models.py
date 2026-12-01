from django.db import models
from django.conf import settings


class Defect(models.Model):
    """缺陷"""

    STATUS_CHOICES = [
        ('pending', '待确认'),
        ('open', '新建'),
        ('in_progress', '处理中'),
        ('resolved', '已解决'),
        ('closed', '已关闭'),
        ('reopened', '重新打开'),
    ]
    SEVERITY_CHOICES = [
        ('critical', '致命'),
        ('major', '严重'),
        ('minor', '一般'),
        ('trivial', '建议'),
    ]
    PRIORITY_CHOICES = [
        ('urgent', '紧急'),
        ('high', '高'),
        ('medium', '中'),
        ('low', '低'),
    ]
    CATEGORY_CHOICES = [
        ('functional', '功能缺陷'),
        ('performance', '性能缺陷'),
        ('interface', '界面缺陷'),
        ('security', '安全缺陷'),
        ('compatibility', '兼容性缺陷'),
        ('other', '其他'),
    ]

    # 基础信息
    title = models.CharField(max_length=200, verbose_name='缺陷标题')
    description = models.TextField(verbose_name='缺陷描述')
    category = models.CharField(max_length=50, choices=CATEGORY_CHOICES, default='functional', verbose_name='缺陷类型')

    # 关联
    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE, related_name='defects', verbose_name='所属项目'
    )
    testcase = models.ForeignKey(
        'testcases.TestCase', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='defects', verbose_name='关联用例'
    )
    test_run_case = models.ForeignKey(
        'executions.TestRunCase', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='defect_links', verbose_name='关联执行记录'
    )
    version = models.ForeignKey(
        'versions.Version', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='defects', verbose_name='发现版本'
    )

    # 分类
    severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, default='minor', verbose_name='严重等级')
    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default='medium', verbose_name='优先级')

    # 状态流转
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='open', verbose_name='状态')
    # 自动化编排（方案 v3）：执行失败自动建账的待确认缺陷
    is_auto_generated = models.BooleanField(default=False, verbose_name='自动生成')
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name='confirmed_defects',
        on_delete=models.SET_NULL, null=True, blank=True, verbose_name='确认人')
    confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name='确认时间')

    # 人员
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name='created_defects',
        on_delete=models.SET_NULL, null=True, verbose_name='报告人'
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name='assigned_defects',
        on_delete=models.SET_NULL, null=True, blank=True, verbose_name='处理人'
    )

    # 复现信息
    environment = models.TextField(blank=True, verbose_name='复现环境')
    steps_to_reproduce = models.TextField(blank=True, verbose_name='复现步骤')
    expected_result = models.TextField(blank=True, verbose_name='预期结果')
    actual_result = models.TextField(blank=True, verbose_name='实际结果')

    # 时间
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')
    resolved_at = models.DateTimeField(null=True, blank=True, verbose_name='解决时间')
    closed_at = models.DateTimeField(null=True, blank=True, verbose_name='关闭时间')

    class Meta:
        db_table = 'defects'
        verbose_name = '缺陷'
        verbose_name_plural = '缺陷'
        ordering = ['-created_at']

    def __str__(self):
        return f'#{self.id} {self.title}'


class DefectComment(models.Model):
    """缺陷评论"""

    defect = models.ForeignKey(Defect, related_name='comments', on_delete=models.CASCADE, verbose_name='缺陷')
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, verbose_name='评论人'
    )
    content = models.TextField(verbose_name='评论内容')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='评论时间')

    class Meta:
        db_table = 'defect_comments'
        verbose_name = '缺陷评论'
        verbose_name_plural = '缺陷评论'
        ordering = ['created_at']

    def __str__(self):
        return f'{self.defect} - {self.author}'


class DefectHistory(models.Model):
    """缺陷变更历史"""

    defect = models.ForeignKey(Defect, related_name='history_records', on_delete=models.CASCADE, verbose_name='缺陷')
    field = models.CharField(max_length=50, verbose_name='变更字段')
    old_value = models.TextField(blank=True, default='', verbose_name='旧值')
    new_value = models.TextField(blank=True, default='', verbose_name='新值')
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, verbose_name='操作人'
    )
    changed_at = models.DateTimeField(auto_now_add=True, verbose_name='操作时间')

    class Meta:
        db_table = 'defect_histories'
        verbose_name = '缺陷历史'
        verbose_name_plural = '缺陷历史'
        ordering = ['-changed_at']

    def __str__(self):
        return f'{self.defect} - {self.field}'
