# -*- coding: utf-8 -*-
"""安全扫描数据模型（方案 §6.1）。

5 张表：
- ``ScanTask``        扫描任务（含目标配置）
- ``ScanRun``         执行记录（引擎降级状态、计数）
- ``Finding``         归一化漏洞（本模块最值钱的设计）
- ``FindingIgnore``   白名单（按 fingerprint）
- ``ApiSecurityRule`` 接口安全规则库（S4 自研接口安全测试用）

⚠️ 安全约束（方案 §6.1.1）：
- ``Finding.raw`` 含源码片段，属**敏感数据**，列表序列化器不返回，仅详情返回
- 所有 ViewSet 的 ``get_queryset`` 必须按"项目 owner 或 member"过滤
- 扫描路径必须限制在 BASE_DIR 内，防路径穿越
"""
from django.db import models
from django.contrib.auth import get_user_model
from django.utils import timezone

User = get_user_model()

#: 统一严重度（各引擎原始值映射到这里）
SEVERITY_CRITICAL = 'critical'
SEVERITY_HIGH = 'high'
SEVERITY_MEDIUM = 'medium'
SEVERITY_LOW = 'low'
SEVERITY_INFO = 'info'
SEVERITY_CHOICES = [
    (SEVERITY_CRITICAL, '严重'),
    (SEVERITY_HIGH, '高危'),
    (SEVERITY_MEDIUM, '中危'),
    (SEVERITY_LOW, '低危'),
    (SEVERITY_INFO, '提示'),
]
#: 排序权重：列表默认按严重度倒序展示
SEVERITY_ORDER = {
    SEVERITY_CRITICAL: 5, SEVERITY_HIGH: 4, SEVERITY_MEDIUM: 3,
    SEVERITY_LOW: 2, SEVERITY_INFO: 1,
}

#: 各扫描引擎标识符（与 Finding.engine 的 choices 对齐）。adapters 必须用这些常量，
#: 避免散落字符串拼写不一致。
ENGINE_SEMGREP = 'semgrep'
ENGINE_BANDIT = 'bandit'
ENGINE_PIP_AUDIT = 'pip_audit'
ENGINE_NPM_AUDIT = 'npm_audit'
ENGINE_DETECT_SECRETS = 'detect_secrets'
ENGINE_API_SECURITY = 'api_security'
ENGINE_CHOICES = [
    (ENGINE_SEMGREP, 'Semgrep'),
    (ENGINE_BANDIT, 'Bandit'),
    (ENGINE_PIP_AUDIT, 'pip-audit'),
    (ENGINE_NPM_AUDIT, 'npm audit'),
    (ENGINE_DETECT_SECRETS, 'detect-secrets'),
    (ENGINE_API_SECURITY, '接口安全'),
]


class ScanTask(models.Model):
    """扫描任务（含目标配置，不再单拆 ScanTarget）。"""

    TARGET_CODE = 'code'
    TARGET_DEPS = 'deps'
    TARGET_API = 'api'
    TARGET_CHOICES = [
        (TARGET_CODE, '源码'),
        (TARGET_DEPS, '依赖'),
        (TARGET_API, '接口'),
    ]

    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE,
        related_name='sec_scan_tasks', verbose_name='所属项目',
    )
    name = models.CharField(max_length=200, verbose_name='任务名称')
    description = models.TextField(blank=True, default='', verbose_name='描述')

    target_type = models.CharField(
        max_length=20, choices=TARGET_CHOICES, default=TARGET_CODE, verbose_name='目标类型',
    )
    #: 启用的引擎列表，如 ["semgrep","bandit","detect_secrets"]
    engines = models.JSONField(default=list, verbose_name='启用引擎')
    #: 代码/依赖的相对路径（相对 BASE_DIR），默认 '.' 与 'frontend/'
    scan_path = models.CharField(max_length=500, blank=True, default='', verbose_name='扫描路径')
    #: api 类型时的目标环境
    environment = models.ForeignKey(
        'projects.ProjectEnvironment', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='sec_scan_tasks', verbose_name='目标环境',
    )
    #: 引擎参数、排除路径、severity 阈值
    config = models.JSONField(default=dict, verbose_name='扫描配置')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_sec_scan_tasks', verbose_name='创建人',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'sec_scan_tasks'
        verbose_name = '扫描任务'
        verbose_name_plural = '扫描任务'
        ordering = ['-updated_at']
        indexes = [models.Index(fields=['project', '-updated_at'])]

    def __str__(self):
        return self.name

    @property
    def engine_display(self):
        from .adapters import ADAPTERS
        return [ADAPTERS.get(e).display if ADAPTERS.get(e) else e for e in (self.engines or [])]


class ScanRun(models.Model):
    """扫描执行记录。"""

    STATUS_PENDING = 'pending'
    STATUS_RUNNING = 'running'
    STATUS_SUCCESS = 'success'
    STATUS_FAILED = 'failed'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_PENDING, '等待中'),
        (STATUS_RUNNING, '扫描中'),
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

    task = models.ForeignKey(
        ScanTask, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='runs', verbose_name='所属任务',
    )
    # 冗余项目字段：Finding 列表按项目过滤时避免 run→task→project 三次 JOIN
    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE,
        related_name='sec_scan_runs', verbose_name='所属项目',
    )
    #: 参数快照（target_type / engines / scan_path / config），保证历史可复现
    config_snapshot = models.JSONField(default=dict, verbose_name='参数快照')

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, verbose_name='状态')
    trigger_type = models.CharField(max_length=20, choices=TRIGGER_CHOICES, default=TRIGGER_MANUAL, verbose_name='触发方式')

    started_at = models.DateTimeField(null=True, blank=True, verbose_name='开始时间')
    finished_at = models.DateTimeField(null=True, blank=True, verbose_name='结束时间')
    #: 心跳（R15 僵尸判定）：由 on_event 节流写入，超 30 分钟无更新即判僵尸
    last_heartbeat = models.DateTimeField(null=True, blank=True, verbose_name='最后心跳')

    #: {"critical":0,"high":2,"medium":5,"low":10,"info":3}
    counts = models.JSONField(default=dict, verbose_name='漏洞计数')
    #: {"semgrep":"ok","npm":"skipped:no-node"} —— 降级也必须记录，不能静默
    engine_status = models.JSONField(default=dict, verbose_name='引擎状态')
    #: 各引擎实际扫描文件数：{"semgrep": 128}。为 0 说明工具没扫到东西，前端要告警
    engine_files = models.JSONField(default=dict, verbose_name='引擎扫描文件数')

    error_message = models.TextField(blank=True, default='', verbose_name='错误信息')
    artifacts = models.JSONField(default=dict, verbose_name='产物路径')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_sec_scan_runs', verbose_name='创建人',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'sec_scan_runs'
        verbose_name = '扫描执行'
        verbose_name_plural = '扫描执行'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['project', '-created_at']),
            models.Index(fields=['status']),
        ]

    def __str__(self):
        return f"ScanRun #{self.pk} ({self.get_status_display()})"

    @property
    def duration(self):
        if not self.started_at:
            return 0.0
        end = self.finished_at or self.started_at
        return round((end - self.started_at).total_seconds(), 3)

    @property
    def task_name(self):
        return self.task.name if self.task else ''

    @property
    def total_findings(self):
        return sum((self.counts or {}).values())


class Finding(models.Model):
    """归一化漏洞。

    各引擎输出格式各异，统一收敛到这里。``fingerprint`` 是跨次扫描去重的唯一键。
    """

    ENGINE_SEMGREP = 'semgrep'
    ENGINE_BANDIT = 'bandit'
    ENGINE_PIP_AUDIT = 'pip_audit'
    ENGINE_NPM_AUDIT = 'npm_audit'
    ENGINE_DETECT_SECRETS = 'detect_secrets'
    ENGINE_API_SECURITY = 'api_security'
    ENGINE_CHOICES = [
        (ENGINE_SEMGREP, 'Semgrep'),
        (ENGINE_BANDIT, 'Bandit'),
        (ENGINE_PIP_AUDIT, 'pip-audit'),
        (ENGINE_NPM_AUDIT, 'npm audit'),
        (ENGINE_DETECT_SECRETS, 'detect-secrets'),
        (ENGINE_API_SECURITY, '接口安全'),
    ]

    STATUS_OPEN = 'open'
    STATUS_IGNORED = 'ignored'
    STATUS_FIXED = 'fixed'
    STATUS_CHOICES = [
        (STATUS_OPEN, '待处理'),
        (STATUS_IGNORED, '已忽略'),
        (STATUS_FIXED, '已修复'),
    ]

    run = models.ForeignKey(
        ScanRun, on_delete=models.CASCADE, related_name='findings', verbose_name='所属执行',
    )
    # 冗余字段：列表按项目过滤时避免 run→task→project 三次 JOIN（与 PerfTestRun 一致）
    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE,
        related_name='sec_findings', verbose_name='所属项目', db_index=True,
    )

    engine = models.CharField(max_length=32, choices=ENGINE_CHOICES, verbose_name='引擎')
    rule_id = models.CharField(max_length=200, blank=True, default='', verbose_name='规则ID')

    severity = models.CharField(max_length=16, choices=SEVERITY_CHOICES, default=SEVERITY_INFO, verbose_name='严重度')
    #: 引擎原始值，保留可追溯性
    raw_severity = models.CharField(max_length=32, blank=True, default='', verbose_name='原始严重度')

    title = models.CharField(max_length=500, verbose_name='标题')
    description = models.TextField(blank=True, default='', verbose_name='描述')

    #: URL / 文件路径 / 包名
    target = models.CharField(max_length=500, blank=True, default='', verbose_name='目标')
    #: SAST：文件+行号；接口安全：接口路径+参数；SCA：依赖名+版本
    location = models.CharField(max_length=500, blank=True, default='', verbose_name='位置')

    cwe = models.CharField(max_length=32, blank=True, default='', verbose_name='CWE')
    cve = models.CharField(max_length=32, blank=True, default='', verbose_name='CVE')

    #: hash(engine + rule_id + target + location) —— 同一问题跨扫描的稳定标识
    #: （白名单持久化 + 跨次聚合的分组键）。**不是**行级唯一键，见类 docstring。
    fingerprint = models.CharField(max_length=64, db_index=True, verbose_name='指纹')

    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_OPEN, verbose_name='状态')
    #: 引擎原始 JSON（含源码片段，敏感）
    raw = models.JSONField(default=dict, verbose_name='原始数据')

    first_seen_at = models.DateTimeField(auto_now_add=True, verbose_name='首次发现')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'sec_findings'
        verbose_name = '漏洞'
        verbose_name_plural = '漏洞'
        ordering = ['-first_seen_at']
        # ⚠️ 刻意**不加** (project, fingerprint) 唯一约束：本表是"每次扫描一份观测快照"，
        # 加了唯一约束就必须合并历史行 → 丢掉每次扫描的 raw 证据包，且会破坏
        # "按 run 查本次发现"（历史行的 run 被覆盖成最新 run）。
        # 跨次去重放在查询层做，见类 docstring。
        indexes = [
            models.Index(fields=['project', 'severity']),
            models.Index(fields=['run', 'severity']),
            models.Index(fields=['fingerprint']),
        ]

    def __str__(self):
        return f"[{self.get_severity_display()}] {self.title[:60]}"

    @staticmethod
    def make_fingerprint(engine: str, rule_id: str, target: str, location: str) -> str:
        """跨次扫描去重键。四个要素缺一不可：
        同一规则在同一文件不同行是不同漏洞；不同规则在同一行也是不同漏洞。
        """
        import hashlib
        raw = f'{engine}|{rule_id}|{target}|{location}'
        return hashlib.sha256(raw.encode('utf-8', errors='replace')).hexdigest()[:64]


class FindingIgnore(models.Model):
    """漏洞白名单（按 fingerprint，跨次扫描持续生效）。

    与 ``Finding`` 不同，本表是**真跨次**的：``(project, fingerprint)`` 唯一，
    新增扫描命中即直接落 ``ignored``。

    ``expires_at`` 为 ``null`` 表示长期有效；**到期的白名单不再压制**新漏洞
    （判断必须走 :meth:`effective_fingerprints`）。
    """

    REASON_FALSE_POSITIVE = 'false_positive'
    REASON_ACCEPTED = 'accepted'
    REASON_FIXED = 'fixed'
    REASON_CHOICES = [
        (REASON_FALSE_POSITIVE, '误报'),
        (REASON_ACCEPTED, '风险已接受'),
        (REASON_FIXED, '已修复'),
    ]

    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE,
        related_name='sec_finding_ignores', verbose_name='所属项目',
    )
    fingerprint = models.CharField(max_length=64, db_index=True, verbose_name='指纹')
    reason = models.CharField(max_length=32, choices=REASON_CHOICES, default=REASON_FALSE_POSITIVE, verbose_name='原因')
    note = models.TextField(blank=True, default='', verbose_name='备注')
    #: null 表示长期有效
    expires_at = models.DateTimeField(null=True, blank=True, verbose_name='过期时间')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_sec_ignores', verbose_name='创建人',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')

    class Meta:
        db_table = 'sec_finding_ignores'
        verbose_name = '漏洞白名单'
        verbose_name_plural = '漏洞白名单'
        ordering = ['-created_at']
        unique_together = [('project', 'fingerprint')]

    def __str__(self):
        return f"{self.fingerprint[:12]} ({self.get_reason_display()})"

    @property
    def expired(self):
        """``expires_at`` 是否已过期。过期的白名单**不再压制**漏洞，但记录保留便于审计。"""
        return self.expires_at is not None and self.expires_at < timezone.now()

    @property
    def effective(self):
        """当前是否仍然生效（未被过期）。"""
        return not self.expired

    @classmethod
    def effective_fingerprints(cls, project, at=None):
        """该项目当前**仍然生效**的白名单指纹集合。

        ⚠️ 所有"是否命中白名单"的判断都必须走本方法 —— 直接用
        ``filter(project=...)`` 会把**已过期**的白名单也当成生效
        （历史 bug：``expires_at`` 字段写进了库但从未被任何查询使用，
        导致"临时加白 7 天"这个能力实际不存在）。
        """
        return cls.objects.filter(project=project).filter(
            models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=at or timezone.now())
        ).values_list('fingerprint', flat=True)


class ApiSecurityRule(models.Model):
    """接口安全测试规则库（S4 自研接口安全测试用）。"""

    CAT_SQLI = 'sqli'
    CAT_XSS = 'xss'
    CAT_PATH_TRAVERSAL = 'path_traversal'
    CAT_CMDI = 'cmdi'
    CAT_IDOR = 'idor'
    CAT_UNAUTH = 'unauth'
    CAT_SENSITIVE_LEAK = 'sensitive_leak'
    CATEGORY_CHOICES = [
        (CAT_SQLI, 'SQL 注入'),
        (CAT_XSS, '跨站脚本 XSS'),
        (CAT_PATH_TRAVERSAL, '路径穿越'),
        (CAT_CMDI, '命令注入'),
        (CAT_IDOR, '越权访问 IDOR'),
        (CAT_UNAUTH, '未授权访问'),
        (CAT_SENSITIVE_LEAK, '敏感信息泄露'),
    ]

    RISK_SAFE = 'safe'
    RISK_DANGEROUS = 'dangerous'
    RISK_CHOICES = [
        (RISK_SAFE, '安全（只读无副作用）'),
        (RISK_DANGEROUS, '危险（可能写数据）'),
    ]

    category = models.CharField(max_length=32, choices=CATEGORY_CHOICES, verbose_name='类别')
    name = models.CharField(max_length=200, verbose_name='规则名称')
    description = models.TextField(blank=True, default='', verbose_name='描述')
    #: 支持 {{param}} 占位
    payload_template = models.TextField(verbose_name='Payload 模板')
    #: {"type":"regex|status|jsonpath","expr":"...","expect":true}
    matcher = models.JSONField(default=dict, verbose_name='判定规则')
    #: 默认只跑 safe；dangerous 需显式二次确认
    risk_level = models.CharField(max_length=16, choices=RISK_CHOICES, default=RISK_SAFE, verbose_name='风险等级')
    #: 命中后写入 Finding.severity 的严重度（S4 方案 §5.6 选项 A：可调，而非按类别硬编码）
    severity = models.CharField(
        max_length=16, choices=SEVERITY_CHOICES, default=SEVERITY_MEDIUM, verbose_name='严重度',
    )

    is_builtin = models.BooleanField(default=False, verbose_name='内置规则')
    is_active = models.BooleanField(default=True, verbose_name='启用')
    #: null = 全局内置
    project = models.ForeignKey(
        'projects.Project', on_delete=models.CASCADE, null=True, blank=True,
        related_name='sec_api_rules', verbose_name='所属项目',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')

    class Meta:
        db_table = 'sec_api_rules'
        verbose_name = '接口安全规则'
        verbose_name_plural = '接口安全规则'
        ordering = ['category', 'name']

    def __str__(self):
        return f"[{self.get_category_display()}] {self.name}"
