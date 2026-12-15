# -*- coding: utf-8 -*-
"""自动化编排运行模型（方案 v3：docs/AI用例采纳后自动化编排方案_2026-11-27_v3.md）。

载体决策：新建独立 AutomationFlowRun，不复用 PipelineRun——
本流程含 awaiting_confirmation 人工暂停态，pipeline 状态机无此语义。
"""
import uuid

from django.conf import settings
from django.db import models


class AutomationFlowRun(models.Model):
    """一次「用例采纳 → 生成脚本 → 执行 → 报告/缺陷」编排运行。"""

    STATUS_CREATED = 'created'
    STATUS_QUEUED = 'queued'
    STATUS_ALLOCATING = 'allocating'
    STATUS_GENERATING_UI = 'generating_ui'
    STATUS_GENERATING_API = 'generating_api'
    STATUS_EXECUTING = 'executing'
    STATUS_REPORTING_INITIAL = 'reporting_initial'
    STATUS_AWAITING_CONFIRMATION = 'awaiting_confirmation'
    STATUS_REPORTING_FINAL = 'reporting_final'
    STATUS_COMPLETED = 'completed'
    STATUS_FAILED = 'failed'
    STATUS_CANCELLED = 'cancelled'

    STATUS_CHOICES = [
        (STATUS_CREATED, '已创建'),
        (STATUS_QUEUED, '排队中'),
        (STATUS_ALLOCATING, '分配中'),
        (STATUS_GENERATING_UI, '生成UI脚本'),
        (STATUS_GENERATING_API, '生成接口脚本'),
        (STATUS_EXECUTING, '执行中'),
        (STATUS_REPORTING_INITIAL, '生成初版报告'),
        (STATUS_AWAITING_CONFIRMATION, '待缺陷确认'),
        (STATUS_REPORTING_FINAL, '生成终版报告'),
        (STATUS_COMPLETED, '已完成'),
        (STATUS_FAILED, '失败'),
        (STATUS_CANCELLED, '已取消'),
    ]

    # 可重跑的终态（方案 3.6）
    RERUNNABLE_STATUSES = [STATUS_FAILED, STATUS_CANCELLED, STATUS_COMPLETED]

    # B5：僵尸巡检判据 —— 6 个运行态（不含 awaiting_confirmation：合法挂起等人工，
    # 绝不能判死；不含 queued/created：走 mark_zombie_runs 的 pending 未领取判据）
    STATUS_RUNNING = (
        STATUS_ALLOCATING, STATUS_GENERATING_UI, STATUS_GENERATING_API,
        STATUS_EXECUTING, STATUS_REPORTING_INITIAL, STATUS_REPORTING_FINAL,
    )
    STATUS_PENDING = STATUS_QUEUED

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE, related_name='automation_flows', verbose_name='所属项目')
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='created_automation_flows',
        verbose_name='创建人')

    status = models.CharField(max_length=40, choices=STATUS_CHOICES, default=STATUS_CREATED,
                              db_index=True, verbose_name='状态')
    current_stage = models.CharField(max_length=40, blank=True, default='', verbose_name='当前阶段')
    progress = models.IntegerField(default=0, verbose_name='进度百分比')

    # 触发时锁定的输入（方案 3.4：用例列表勾选，不与采纳状态绑定）
    source_case_ids = models.JSONField(default=list, blank=True, verbose_name='核心用例ID列表')
    allocation = models.JSONField(default=dict, blank=True, verbose_name='目标体系分配结果')

    # 两套环境（v3 P0-1/P2-7）：UI 用 project.ui_base_url 冻结；接口用 api_testing.Environment
    ui_base_url = models.CharField(max_length=500, blank=True, default='', verbose_name='UI基础URL(冻结)')
    api_environment = models.ForeignKey(
        'api_testing.Environment', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='automation_flows', verbose_name='接口执行环境')
    # 可选页面快照来源（仅来自 pipeline 的 run 才有 page_snapshots）
    source_run = models.ForeignKey(
        'pipeline.PipelineRun', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='automation_flows', verbose_name='快照来源流水线')

    # 输入配置：登录凭据经 VariableCrypto 加密后存 credentials_enc，仅在执行子进程内存解密
    input_config = models.JSONField(default=dict, blank=True, verbose_name='输入配置(含加密凭据)')

    # 执行配置：case_interval_ms 用例间间隔毫秒(0-60000) / retry_failed_once 失败自动重试一次(默认true) /
    # share_login_session 共享登录会话(默认true)
    execution_config = models.JSONField(default=dict, blank=True, verbose_name='执行配置(节奏/重试/会话)')

    artifacts = models.JSONField(default=dict, blank=True, verbose_name='产物')
    stage_logs = models.JSONField(default=list, blank=True, verbose_name='阶段日志')

    last_heartbeat = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name='最后心跳')
    error_message = models.TextField(blank=True, default='', verbose_name='错误信息')

    started_at = models.DateTimeField(null=True, blank=True, verbose_name='开始时间')
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name='完成时间')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'automation_flow_runs'
        verbose_name = '自动化编排'
        verbose_name_plural = '自动化编排'
        ordering = ['-created_at']

    def __str__(self):
        return f'编排 {self.id.hex[:8]} ({self.get_status_display()})'


class AutomationReport(models.Model):
    """编排报告：version 1 初版 / 2 终版（确认缺陷后手动生成）。"""

    flow = models.ForeignKey(
        AutomationFlowRun, on_delete=models.CASCADE, related_name='reports', verbose_name='所属编排')
    version = models.IntegerField(default=1, verbose_name='版本')
    summary = models.JSONField(default=dict, blank=True, verbose_name='统计摘要')
    content = models.JSONField(default=dict, blank=True, verbose_name='报告内容')
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name='generated_automation_reports', verbose_name='生成人')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'automation_flow_reports'
        verbose_name = '编排报告'
        verbose_name_plural = '编排报告'
        unique_together = ['flow', 'version']
        ordering = ['version']


class SelfHealAudit(models.Model):
    """自愈回写审计：AI 自动登记/复用元素的每次操作可查、可回滚（WP4）。

    action=create 时回滚删除该元素并还原步骤为「[需人工绑定]」；
    action=reuse 时回滚仅解绑步骤、保留元素。
    """

    ACTION_CHOICES = [
        ('create', '新建元素'),
        ('reuse', '复用元素'),
    ]

    flow = models.ForeignKey(
        AutomationFlowRun, on_delete=models.CASCADE,
        related_name='self_heal_audits', verbose_name='所属编排')
    element = models.ForeignKey(
        'ui_automation.Element', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='self_heal_audits', verbose_name='登记元素')
    step = models.ForeignKey(
        'ui_automation.TestCaseStep', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='self_heal_audits', verbose_name='绑定步骤')
    action = models.CharField(max_length=10, choices=ACTION_CHOICES, verbose_name='操作')
    strategy = models.CharField(max_length=50, blank=True, default='', verbose_name='定位策略')
    locator_value = models.CharField(max_length=500, blank=True, default='', verbose_name='定位值')
    page_path = models.CharField(max_length=200, blank=True, default='', verbose_name='页面路径')
    step_desc = models.CharField(max_length=500, blank=True, default='', verbose_name='步骤描述')
    reverted = models.BooleanField(default=False, verbose_name='已回滚')
    reverted_at = models.DateTimeField(null=True, blank=True, verbose_name='回滚时间')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')

    class Meta:
        db_table = 'automation_flow_self_heal_audits'
        verbose_name = '自愈回写审计'
        verbose_name_plural = '自愈回写审计'
        ordering = ['-created_at']

    def __str__(self):
        return f'编排报告 v{self.version} ({self.flow_id})'


class AutomationFlowSchedule(models.Model):
    """编排定时调度（WP7）：按节奏自动重跑一组固定用例配置。

    创建时从某个既有编排（模板 run）**快照**用例分配 / UI 地址 / 加密凭据 /
    执行配置——之后模板 run 被删除也不影响调度触发（配置自带，不回查）。
    触发 = 用快照参数 create_flow + run_flow，等价于人工点一次「重跑」。
    """

    TRIGGER_DAILY = 'DAILY'
    TRIGGER_WEEKLY = 'WEEKLY'
    TRIGGER_INTERVAL = 'INTERVAL'
    TRIGGER_CHOICES = [
        (TRIGGER_DAILY, '每天'),
        (TRIGGER_WEEKLY, '每周'),
        (TRIGGER_INTERVAL, '间隔小时'),
    ]

    STATUS_ACTIVE = 'ACTIVE'
    STATUS_PAUSED = 'PAUSED'
    STATUS_CHOICES = [
        (STATUS_ACTIVE, '启用'),
        (STATUS_PAUSED, '暂停'),
    ]

    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE,
        related_name='automation_flow_schedules', verbose_name='所属项目')
    name = models.CharField(max_length=200, verbose_name='调度名称')
    trigger_type = models.CharField(
        max_length=10, choices=TRIGGER_CHOICES, default=TRIGGER_DAILY, verbose_name='触发类型')
    # DAILY: {'time': 'HH:MM'}；WEEKLY: {'weekday': 0-6 周一=0, 'time': 'HH:MM'}；
    # INTERVAL: {'hours': N}（N∈1..168）
    trigger_config = models.JSONField(default=dict, verbose_name='触发配置')
    status = models.CharField(
        max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE,
        db_index=True, verbose_name='状态')

    # 触发配置快照（来源 run 删除后仍可触发）
    template_run = models.ForeignKey(
        AutomationFlowRun, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='schedules_using_template', verbose_name='模板编排')
    allocation = models.JSONField(default=dict, blank=True, verbose_name='用例分配快照')
    ui_base_url = models.CharField(max_length=500, blank=True, default='', verbose_name='UI基础URL快照')
    input_config = models.JSONField(default=dict, blank=True, verbose_name='输入配置快照(含加密凭据)')
    execution_config = models.JSONField(default=dict, blank=True, verbose_name='执行配置快照')
    api_environment_id = models.IntegerField(null=True, blank=True, verbose_name='接口环境ID快照')
    source_pipeline_run = models.ForeignKey(
        'pipeline.PipelineRun', on_delete=models.SET_NULL, null=True,
        blank=True, related_name='schedules_using_pipeline',
        verbose_name='流水线来源快照')

    # 运行统计
    last_run_time = models.DateTimeField(null=True, blank=True, verbose_name='上次触发时间')
    next_run_time = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name='下次触发时间')
    total_runs = models.IntegerField(default=0, verbose_name='累计触发')
    successful_runs = models.IntegerField(default=0, verbose_name='触发成功')
    failed_runs = models.IntegerField(default=0, verbose_name='触发失败')
    last_result = models.JSONField(default=dict, blank=True, verbose_name='最近触发结果')
    last_flow = models.ForeignKey(
        AutomationFlowRun, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='scheduled_from', verbose_name='最近触发的编排')

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='automation_flow_schedules', verbose_name='创建人')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'automation_flow_schedules'
        verbose_name = '编排定时调度'
        verbose_name_plural = '编排定时调度'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} ({self.get_trigger_type_display()})'

    # ---------------- 调度核心（对齐 UiScheduledTask 模式） ----------------

    def calculate_next_run(self, from_time=None):
        """按触发类型计算下次触发时间（项目本地时区）。"""
        from datetime import timedelta
        from django.utils import timezone as dj_tz

        base = dj_tz.localtime(from_time or dj_tz.now())
        cfg = self.trigger_config or {}

        if self.trigger_type == self.TRIGGER_DAILY:
            hh, mm = self._parse_hhmm(cfg.get('time'), '09:00')
            nxt = base.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if nxt <= base:
                nxt += timedelta(days=1)
            return nxt

        if self.trigger_type == self.TRIGGER_WEEKLY:
            hh, mm = self._parse_hhmm(cfg.get('time'), '09:00')
            weekday = int(cfg.get('weekday', 1))  # 周一=0 … 周日=6
            days_ahead = (weekday - base.weekday()) % 7
            nxt = (base + timedelta(days=days_ahead)).replace(
                hour=hh, minute=mm, second=0, microsecond=0)
            if nxt <= base:
                nxt += timedelta(days=7)
            return nxt

        # INTERVAL：从基准时间起每 N 小时
        hours = max(1, min(168, int(cfg.get('hours', 24))))
        return base + timedelta(hours=hours)

    @staticmethod
    def _parse_hhmm(value, default='09:00'):
        try:
            parts = str(value or default).split(':')
            hh = max(0, min(23, int(parts[0])))
            mm = max(0, min(59, int(parts[1])))
            return hh, mm
        except (ValueError, IndexError):
            hh, mm = default.split(':')
            return int(hh), int(mm)

    def should_run_now(self):
        return (self.status == self.STATUS_ACTIVE
                and self.next_run_time is not None
                and self.next_run_time <= dj_now())

    def mark_triggered(self, ok, result=None, flow=None):
        """触发后推进统计与 next_run_time。"""
        self.last_run_time = dj_now()
        self.total_runs += 1
        if ok:
            self.successful_runs += 1
        else:
            self.failed_runs += 1
        self.last_result = result or {}
        if flow is not None:
            self.last_flow = flow
        try:
            self.next_run_time = self.calculate_next_run()
        except Exception:
            self.next_run_time = None
        self.save(update_fields=[
            'last_run_time', 'total_runs', 'successful_runs', 'failed_runs',
            'last_result', 'last_flow', 'next_run_time', 'updated_at',
        ])


def dj_now():
    from django.utils import timezone as dj_tz
    return dj_tz.now()
