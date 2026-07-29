from django.db import models
from django.contrib.auth import get_user_model

User = get_user_model()


class VariableGroup(models.Model):
    """变量组模型 - 按项目/环境组织变量"""
    SCOPE_CHOICES = [
        ('PROJECT', '项目级'),
        ('ENVIRONMENT', '环境级'),
        ('GLOBAL', '全局'),
    ]

    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE,
        related_name='variable_groups', verbose_name='所属项目',
        null=True, blank=True,  # GLOBAL scope has no project
    )
    name = models.CharField(max_length=200, verbose_name='组名称')
    description = models.TextField(blank=True, verbose_name='描述')
    scope = models.CharField(max_length=20, choices=SCOPE_CHOICES, default='PROJECT', verbose_name='作用范围')
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, verbose_name='创建人')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'variable_groups'
        verbose_name = '变量组'
        verbose_name_plural = '变量组'
        ordering = ['-created_at']

    def __str__(self):
        scope_label = dict(self.SCOPE_CHOICES).get(self.scope, self.scope)
        return f"{self.name} ({scope_label})"


class Variable(models.Model):
    """变量模型 - 支持字符串/密钥/数字/布尔类型"""
    TYPE_CHOICES = [
        ('string', '字符串'),
        ('secret', '密钥'),
        ('number', '数字'),
        ('boolean', '布尔'),
    ]

    group = models.ForeignKey(
        VariableGroup, on_delete=models.CASCADE,
        related_name='variables', verbose_name='所属组',
    )
    key = models.CharField(max_length=100, verbose_name='变量名')
    value = models.TextField(verbose_name='变量值')  # secret type stored as Fernet encrypted
    type = models.CharField(max_length=20, choices=TYPE_CHOICES, default='string', verbose_name='类型')
    description = models.TextField(blank=True, verbose_name='描述')
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, verbose_name='创建人')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'variables'
        verbose_name = '变量'
        verbose_name_plural = '变量'
        ordering = ['key']
        unique_together = ['group', 'key']

    def __str__(self):
        return f"{self.key} ({self.group.name})"
