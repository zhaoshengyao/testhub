# -*- coding: utf-8 -*-
"""性能测试（Locust）数据模型。

三张核心表（方案 §5.1）：
- PerfScenario      压测场景（script 上传 / form 表单配置）
- PerfTestRun       压测执行记录（参数快照 + 状态 + 汇总 + 产物）
- PerfMetricSample  实时采样点（曲线与报告数据源，字段对齐 locust stats_history.csv）

环境复用 ``projects.ProjectEnvironment``（项目统一环境），不用 api_testing.Environment。
"""
import logging

from django.db import models
from django.contrib.auth import get_user_model
from django.utils import timezone

User = get_user_model()
logger = logging.getLogger(__name__)


class PerfScenario(models.Model):
    """压测场景。"""

    MODE_SCRIPT = 'script'
    MODE_FORM = 'form'
    MODE_CHOICES = [
        (MODE_SCRIPT, '脚本模式'),
        (MODE_FORM, '表单模式'),
    ]

    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE,
        related_name='perf_scenarios', verbose_name='所属项目',
    )
    name = models.CharField(max_length=200, verbose_name='场景名称')
    description = models.TextField(blank=True, default='', verbose_name='描述')
    mode = models.CharField(max_length=10, choices=MODE_CHOICES, default=MODE_FORM, verbose_name='模式')

    # script 模式：用户在线编辑 / 上传的 locustfile 源码
    locustfile = models.TextField(blank=True, default='', verbose_name='Locustfile 源码')

    # form 模式：从**项目接口列表**选择的接口 + 权重（压测侧不新建接口）
    #
    # ⚠️ 只存**引用**，不存快照 ——「压测永远跟着接口走」：
    #   {"tasks": [{"request_id": 12, "weight": 3}, ...],
    #    "source": "api_testing.ApiRequest", "resolve_at": "runtime"}
    # 由 api_snapshot.store_form_config() 在保存时写入（只做引用归一 + 能力边界 fail-fast）。
    # method / path / 请求头 / 参数 / 请求体 / 鉴权 / 断言在**执行那一刻**由
    # api_snapshot.rebuild_form_config() 现读接口定义算出；接口改了就自动跟随。
    # 单次执行实际压的请求快照落在 PerfTestRun.config['form_config']（可追溯证据）。
    form_config = models.JSONField(default=dict, verbose_name='表单配置')

    # 默认执行参数（执行时可覆盖）
    default_users = models.IntegerField(default=10, verbose_name='默认并发用户数')
    default_spawn_rate = models.IntegerField(default=1, verbose_name='默认每秒启动用户数')
    default_run_time = models.CharField(max_length=20, default='1m', verbose_name='默认运行时长',
                                        help_text='locust -t 格式，如 30s / 1m / 5m')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_perf_scenarios', verbose_name='创建人',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'perf_scenarios'
        verbose_name = '压测场景'
        verbose_name_plural = '压测场景'
        ordering = ['-updated_at']
        indexes = [
            models.Index(fields=['project', '-updated_at']),
        ]

    def __str__(self):
        return self.name


class PerfTestRun(models.Model):
    """压测执行记录。"""

    STATUS_PENDING = 'pending'
    STATUS_RUNNING = 'running'
    STATUS_SUCCESS = 'success'
    STATUS_FAILED = 'failed'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_PENDING, '等待中'),
        (STATUS_RUNNING, '执行中'),
        (STATUS_SUCCESS, '成功'),
        (STATUS_FAILED, '失败'),
        (STATUS_CANCELLED, '已取消'),
    ]

    TRIGGER_MANUAL = 'manual'
    TRIGGER_SCHEDULED = 'scheduled'
    TRIGGER_API = 'api'
    TRIGGER_CHOICES = [
        (TRIGGER_MANUAL, '手动'),
        (TRIGGER_SCHEDULED, '定时'),
        (TRIGGER_API, 'API'),
    ]

    scenario = models.ForeignKey(
        PerfScenario, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='runs', verbose_name='所属场景',
    )
    # 冗余项目字段，便于按项目筛选（避免 scenario→project 二次 JOIN），与方案 §5.1 一致
    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE,
        related_name='perf_test_runs', verbose_name='所属项目',
    )
    environment = models.ForeignKey(
        'projects.ProjectEnvironment', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='perf_test_runs', verbose_name='目标环境',
    )

    # 执行参数快照（users/spawn_rate/run_time/host/自定义 env），保证历史可复现
    config = models.JSONField(default=dict, verbose_name='执行参数快照')

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, verbose_name='状态')
    trigger_type = models.CharField(max_length=20, choices=TRIGGER_CHOICES, default=TRIGGER_MANUAL, verbose_name='触发方式')

    started_at = models.DateTimeField(null=True, blank=True, verbose_name='开始时间')
    finished_at = models.DateTimeField(null=True, blank=True, verbose_name='结束时间')
    #: 心跳（R15 僵尸判定）：由采样/事件回调节流写入，超 30 分钟无更新即判僵尸
    last_heartbeat = models.DateTimeField(null=True, blank=True, verbose_name='最后心跳')

    # 最终聚合：总请求数、失败率、RPS、P50/P95/P99、各接口明细
    stats_summary = models.JSONField(default=dict, verbose_name='统计汇总')
    # 产物路径：{"csv_dir": "...", "html_report": "..."}
    artifacts = models.JSONField(default=dict, verbose_name='产物路径')

    error_message = models.TextField(blank=True, default='', verbose_name='错误信息')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_perf_test_runs', verbose_name='创建人',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'perf_test_runs'
        verbose_name = '压测执行'
        verbose_name_plural = '压测执行'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['project', '-created_at']),
            models.Index(fields=['status']),
        ]

    def __str__(self):
        return f"PerfRun #{self.pk} ({self.get_status_display()})"

    @property
    def duration(self):
        if not self.started_at:
            return 0.0
        end = self.finished_at or self.started_at
        return round((end - self.started_at).total_seconds(), 3)

    @property
    def scenario_name(self):
        return self.scenario.name if self.scenario else ''


class PerfMetricSample(models.Model):
    """实时采样点。

    字段与 locust ``stats_history.csv`` 实测列一一对应（方案 §5.1）。
    实时曲线只取 ``Name == "Aggregated"`` 行，接口级明细在结束时从 stats.csv 读一次。
    """

    run = models.ForeignKey(
        PerfTestRun, on_delete=models.CASCADE, related_name='samples', verbose_name='所属执行',
    )
    ts = models.DateTimeField(verbose_name='采样时间', help_text='由 CSV Timestamp（Unix 秒）转换')
    elapsed = models.IntegerField(default=0, verbose_name='相对耗时(秒)', help_text='ts − 首个采样点 ts')

    user_count = models.IntegerField(default=0, verbose_name='并发用户数')
    rps = models.FloatField(default=0, verbose_name='每秒请求数')
    fail_rps = models.FloatField(default=0, verbose_name='每秒失败数')

    avg_ms = models.FloatField(default=0, verbose_name='平均响应时间(ms)')
    p50 = models.FloatField(null=True, blank=True, verbose_name='P50(ms)')
    p95 = models.FloatField(null=True, blank=True, verbose_name='P95(ms)')
    p99 = models.FloatField(null=True, blank=True, verbose_name='P99(ms)')
    max_ms = models.FloatField(null=True, blank=True, verbose_name='最大响应时间(ms)')

    total_requests = models.IntegerField(default=0, verbose_name='累计请求数')
    total_failures = models.IntegerField(default=0, verbose_name='累计失败数')
    # 计算字段：total_failures ÷ total_requests（除零保护），CSV 里不存在，须自己算
    fail_ratio = models.FloatField(default=0, verbose_name='失败率')

    class Meta:
        db_table = 'perf_metric_samples'
        verbose_name = '压测采样点'
        verbose_name_plural = '压测采样点'
        ordering = ['elapsed']
        indexes = [
            models.Index(fields=['run', 'elapsed']),
        ]

    def __str__(self):
        return f"Sample(run={self.run_id}, elapsed={self.elapsed}s)"


class PerfScheduledTask(models.Model):
    """压测定时任务（P4-a）。

    范式对齐 ``api_testing.ScheduledTask`` / ``ui_automation.UiScheduledTask``
    （字段名尽量一致 —— 便于复用前端组件、也让运维直觉统一）。

    调度入口**不是 Celery Beat**（本项目没有 beat，``CELERY_BEAT_SCHEDULE`` 是死配置），
    而是 ``manage.py run_all_scheduled_tasks`` 的 60s 主循环；「执行」才复用 Celery
    的 longrun 队列（由 ``CELERY_TASK_ROUTES`` 路由）。

    ⚠️ ``users`` / ``spawn_rate`` / ``run_time`` **必须可空** —— "留空"是合法值
    （落 ``None`` / ``''``），执行时回落 ``scenario.default_*``。若声明成非空
    （如 ``default=0``），"留空"根本存不进去、会静默变成 0 并发。
    """

    STATUS_ACTIVE = 'ACTIVE'
    STATUS_PAUSED = 'PAUSED'
    STATUS_COMPLETED = 'COMPLETED'
    STATUS_FAILED = 'FAILED'
    STATUS_CHOICES = [
        (STATUS_ACTIVE, '激活'),
        (STATUS_PAUSED, '暂停'),
        (STATUS_COMPLETED, '已完成'),
        (STATUS_FAILED, '失败'),
    ]

    TRIGGER_CRON = 'CRON'
    TRIGGER_INTERVAL = 'INTERVAL'
    TRIGGER_ONCE = 'ONCE'
    TRIGGER_CHOICES = [
        (TRIGGER_CRON, 'Cron表达式'),
        (TRIGGER_INTERVAL, '固定间隔'),
        (TRIGGER_ONCE, '单次执行'),
    ]

    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE,
        related_name='perf_scheduled_tasks', verbose_name='所属项目',
    )
    name = models.CharField(max_length=200, verbose_name='任务名称')
    description = models.TextField(blank=True, default='', verbose_name='任务描述')

    scenario = models.ForeignKey(
        PerfScenario, on_delete=models.CASCADE,
        related_name='scheduled_tasks', verbose_name='压测场景',
    )
    environment = models.ForeignKey(
        'projects.ProjectEnvironment', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='perf_scheduled_tasks', verbose_name='目标环境',
        help_text='表单模式场景必填 —— 压测 host 由环境决定',
    )

    # 本次执行的参数覆盖；留空 → 执行时回落 scenario.default_*
    users = models.IntegerField(null=True, blank=True, verbose_name='并发用户数')
    spawn_rate = models.IntegerField(null=True, blank=True, verbose_name='每秒启动用户数')
    run_time = models.CharField(max_length=20, blank=True, default='', verbose_name='运行时长',
                                help_text='locust -t 格式，如 30s / 1m / 5m')

    trigger_type = models.CharField(max_length=20, choices=TRIGGER_CHOICES,
                                    default=TRIGGER_CRON, verbose_name='触发器类型')
    cron_expression = models.CharField(max_length=100, blank=True, default='', verbose_name='Cron表达式')
    interval_seconds = models.IntegerField(null=True, blank=True, verbose_name='间隔秒数')
    execute_at = models.DateTimeField(null=True, blank=True, verbose_name='单次执行时间')

    status = models.CharField(max_length=20, choices=STATUS_CHOICES,
                              default=STATUS_ACTIVE, verbose_name='任务状态')
    #: ⚠️ 创建/更新/启用时**必须**由 ``calculate_next_run()`` 写入；否则
    #: ``should_run_now()`` 恒 False → 任务永不触发且不报错（典型静默失效）
    last_run_time = models.DateTimeField(null=True, blank=True, verbose_name='最后运行时间')
    next_run_time = models.DateTimeField(null=True, blank=True, verbose_name='下次运行时间')

    #: 不变式：total_runs == successful_runs + failed_runs + skipped_runs
    #: （total_runs 记"尝试次数"，skipped 是其中"没建 run"的那部分）
    total_runs = models.IntegerField(default=0, verbose_name='总运行次数')
    successful_runs = models.IntegerField(default=0, verbose_name='成功运行次数')
    failed_runs = models.IntegerField(default=0, verbose_name='失败运行次数')
    #: 本模块**新增**语义：R10 并发占用 / 接口已失效 / 缺环境 → 跳过（不建 run、不算失败）
    skipped_runs = models.IntegerField(default=0, verbose_name='跳过次数')

    last_result = models.JSONField(default=dict, verbose_name='最后执行结果')
    error_message = models.TextField(blank=True, default='', verbose_name='错误信息')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_perf_scheduled_tasks', verbose_name='创建者',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'perf_scheduled_tasks'
        verbose_name = '压测定时任务'
        verbose_name_plural = '压测定时任务'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['project', '-updated_at']),
            models.Index(fields=['status']),
        ]

    def __str__(self):
        return f"{self.name} ({self.get_trigger_type_display()})"

    def calculate_next_run(self):
        """计算下次运行时间（照搬 ``api_testing.ScheduledTask`` 的实现）。

        ⚠️ CRON 解析失败**记 warning 并返回 None**，不静默吞异常 —— 否则任务不再被
        调度且无任何日志，运维不可观测。返回 None 的三种情形：CRON 非法 /
        间隔为空 / 单次执行时间已过。
        """
        from datetime import datetime, timedelta

        from croniter import croniter

        now = timezone.now()

        if self.trigger_type == self.TRIGGER_CRON and self.cron_expression:
            try:
                return croniter(self.cron_expression, now).get_next(datetime)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    'calculate_next_run: 解析 CRON 表达式失败（task=%s, expr=%r）: %s',
                    getattr(self, 'pk', None), self.cron_expression, exc,
                )
                return None

        if self.trigger_type == self.TRIGGER_INTERVAL and self.interval_seconds:
            return now + timedelta(seconds=self.interval_seconds)

        if self.trigger_type == self.TRIGGER_ONCE and self.execute_at:
            return self.execute_at if self.execute_at > now else None

        return None

    def should_run_now(self):
        """到点且处于激活态才该跑。

        ⚠️ ``next_run_time is None`` → **恒 False**。所以"新建 ACTIVE 任务"必须写
        ``next_run_time``（见 ``serializers.create/update`` 与 ``views.activate``），
        否则任务永远不被调度、且不报任何错。
        """
        if self.status != self.STATUS_ACTIVE:
            return False

        if not self.next_run_time:
            return False

        return timezone.now() >= self.next_run_time


class PerfBaseline(models.Model):
    """性能基线（P4-b）：把某次成功执行"钉"成对照点，之后的执行与它比。

    同一场景可以有**多条**基线（如"P95 基线""大促基线"）—— 由用户按需选，
    所以不设"每场景仅一条活跃"的约束。

    ⚠️ **不做**独立的 ``BaselineResult`` 表：对比是**纯计算**（读两份
    ``stats_summary`` 现算），落库只会与 run 数据冗余、且随代码/口径变化而陈旧。
    对比结果实时算、按需返回（见 ``baseline.compare_runs``）。

    ``baseline_run`` 允许为空（``SET_NULL``）：基准执行被清理命令删记录时不连带
    删掉基线本身；但**创建时**强制要求它是一个 ``success`` 且 ``stats_summary``
    非空的、属于本场景的执行 —— 否则"基线"本身就没有数可比（见序列化器 validate）。
    """

    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE,
        related_name='perf_baselines', verbose_name='所属项目',
    )
    scenario = models.ForeignKey(
        PerfScenario, on_delete=models.CASCADE,
        related_name='baselines', verbose_name='所属场景',
        help_text='同场景的执行才默认可比',
    )
    name = models.CharField(max_length=200, verbose_name='基线名称')

    baseline_run = models.ForeignKey(
        PerfTestRun, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='baselines', verbose_name='基准执行',
        help_text='必须是该场景的 success 执行且含统计汇总',
    )

    #: 阈值规则（键名映射集中在 ``baseline.METRIC_DEFS``，别散落）：
    #: ``{"p95_ms": 500, "p99_ms": 800, "fail_ratio": 0.01,
    #:    "rps_min": 100, "regression_pct": 0.2}``
    #: ``*_ms`` / ``fail_ratio`` 是**上限**（超出即越阈），``rps_min`` 是**下限**；
    #: ``regression_pct`` = 相对基线允许恶化的百分比上限（超出即越阈）。
    threshold_rules = models.JSONField(default=dict, verbose_name='阈值规则')
    note = models.TextField(blank=True, default='', verbose_name='备注')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_perf_baselines', verbose_name='创建者',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')

    class Meta:
        db_table = 'perf_baselines'
        verbose_name = '性能基线'
        verbose_name_plural = '性能基线'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['project', '-created_at']),
            models.Index(fields=['scenario']),
        ]

    def __str__(self):
        return f"{self.name}（场景 {self.scenario_id}）"
