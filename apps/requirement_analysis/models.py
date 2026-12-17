from django.db import models
from django.db.models import Q
from django.utils import timezone
from apps.users.models import User
from apps.projects.models import Project
from apps.core.crypto_fields import EncryptedCharField
from apps.core.security import validate_ssrf_url
import json
import httpx
import asyncio
from typing import Dict, Any, List, AsyncIterator
import logging

logger = logging.getLogger(__name__)


class RequirementDocument(models.Model):
    """需求文档模型"""
    DOCUMENT_TYPE_CHOICES = [
        ('pdf', 'PDF文档'),
        ('docx', 'Word文档'),
        ('pptx', 'PPT演示'),
        ('xlsx', 'Excel表格'),
        ('txt', '文本文档'),
        ('md', 'Markdown文档'),
        ('csv', 'CSV数据'),
        ('rtf', 'RTF文档'),
        ('html', 'HTML文档'),
        ('image', '图片文档'),
    ]

    STATUS_CHOICES = [
        ('uploaded', '已上传'),
        ('parsing', '解析中'),
        ('parsed', '已解析'),
        ('analyzing', '分析中'),
        ('analyzed', '分析完成'),
        ('failed', '分析失败'),
    ]

    title = models.CharField(max_length=200, verbose_name='文档标题')
    file = models.FileField(upload_to='requirement_docs/%Y/%m/', verbose_name='文档文件')
    document_type = models.CharField(max_length=10, choices=DOCUMENT_TYPE_CHOICES, verbose_name='文档类型')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='uploaded', verbose_name='状态')
    uploaded_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='uploaded_documents',
                                    verbose_name='上传者')
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='requirement_documents',
                                verbose_name='关联项目', null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')
    file_size = models.PositiveIntegerField(verbose_name='文件大小(bytes)', null=True, blank=True)
    extracted_text = models.TextField(verbose_name='提取的文本内容', blank=True)
    parse_method = models.CharField(max_length=20, default='', blank=True, verbose_name='解析方法')
    ocr_used = models.BooleanField(default=False, verbose_name='是否使用OCR')
    page_count = models.PositiveIntegerField(default=0, verbose_name='页数')

    class Meta:
        db_table = 'requirement_documents'
        verbose_name = '需求文档'
        verbose_name_plural = '需求文档'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.title} - {self.get_status_display()}"


class RequirementAnalysis(models.Model):
    """需求分析记录"""
    document = models.OneToOneField(RequirementDocument, on_delete=models.CASCADE, related_name='analysis',
                                    verbose_name='关联文档')
    analysis_report = models.TextField(verbose_name='分析报告', blank=True)
    requirements_count = models.PositiveIntegerField(verbose_name='需求数量', default=0)
    analysis_time = models.FloatField(verbose_name='分析耗时(秒)', null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'requirement_analyses'
        verbose_name = '需求分析'
        verbose_name_plural = '需求分析'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.document.title} - 分析报告"


class BusinessRequirement(models.Model):
    """业务需求模型"""
    REQUIREMENT_TYPE_CHOICES = [
        ('functional', '功能需求'),
        ('performance', '性能需求'),
        ('security', '安全需求'),
        ('usability', '可用性需求'),
        ('interface', '接口需求'),
        ('other', '其他需求'),
    ]

    REQUIREMENT_LEVEL_CHOICES = [
        ('high', '高'),
        ('medium', '中'),
        ('low', '低'),
    ]

    analysis = models.ForeignKey(RequirementAnalysis, on_delete=models.CASCADE, related_name='requirements',
                                 verbose_name='关联分析')
    requirement_id = models.CharField(max_length=50, verbose_name='需求编号')
    requirement_name = models.CharField(max_length=200, verbose_name='需求名称')
    requirement_type = models.CharField(max_length=20, choices=REQUIREMENT_TYPE_CHOICES, verbose_name='需求类型')
    parent_requirement = models.ForeignKey('self', on_delete=models.CASCADE, null=True, blank=True,
                                           verbose_name='父级需求')
    module = models.CharField(max_length=100, verbose_name='所属模块')
    requirement_level = models.CharField(max_length=10, choices=REQUIREMENT_LEVEL_CHOICES, verbose_name='需求级别')
    reviewer = models.CharField(max_length=50, verbose_name='评审人', default='admin')
    estimated_hours = models.PositiveIntegerField(verbose_name='预计工时', default=8)
    description = models.TextField(verbose_name='需求描述')
    acceptance_criteria = models.TextField(verbose_name='验收标准')
    created_at = models.DateTimeField(default=timezone.now, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'business_requirements'
        verbose_name = '业务需求'
        verbose_name_plural = '业务需求'
        ordering = ['-created_at']
        unique_together = ['analysis', 'requirement_id']

    def __str__(self):
        return f"{self.requirement_id} - {self.requirement_name}"


class GeneratedTestCase(models.Model):
    """生成的测试用例模型"""
    PRIORITY_CHOICES = [
        ('P0', '最高优先级'),
        ('P1', '高优先级'),
        ('P2', '中优先级'),
        ('P3', '低优先级'),
    ]

    STATUS_CHOICES = [
        ('generated', '已生成'),
        ('reviewing', '评审中'),
        ('reviewed', '已评审'),
        ('approved', '已批准'),
        ('rejected', '已拒绝'),
        ('adopted', '已采纳'),
        ('discarded', '已弃用'),
    ]

    requirement = models.ForeignKey(BusinessRequirement, on_delete=models.CASCADE, related_name='test_cases',
                                    verbose_name='关联需求')
    case_id = models.CharField(max_length=50, verbose_name='用例编号')
    title = models.CharField(max_length=300, verbose_name='用例标题')
    priority = models.CharField(max_length=5, choices=PRIORITY_CHOICES, verbose_name='优先级')
    precondition = models.TextField(verbose_name='前置条件')
    test_steps = models.TextField(verbose_name='测试步骤')
    expected_result = models.TextField(verbose_name='预期结果')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='generated', verbose_name='状态')
    generated_by_ai = models.CharField(max_length=50, verbose_name='生成AI模型', default='AI-A')
    reviewed_by_ai = models.CharField(max_length=50, verbose_name='评审AI模型', null=True, blank=True)
    review_comments = models.TextField(verbose_name='评审意见', blank=True)
    created_at = models.DateTimeField(default=timezone.now, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'generated_test_cases'
        verbose_name = '生成的测试用例'
        verbose_name_plural = '生成的测试用例'
        ordering = ['-created_at']
        unique_together = ['requirement', 'case_id']

    def __str__(self):
        return f"{self.case_id} - {self.title[:50]}"


class AnalysisTask(models.Model):
    """分析任务模型"""
    TASK_TYPE_CHOICES = [
        ('requirement_analysis', '需求分析'),
        ('testcase_generation', '测试用例生成'),
        ('testcase_review', '测试用例评审'),
    ]

    STATUS_CHOICES = [
        ('pending', '待处理'),
        ('running', '运行中'),
        ('completed', '已完成'),
        ('failed', '失败'),
    ]

    task_id = models.CharField(max_length=100, unique=True, verbose_name='任务ID')
    task_type = models.CharField(max_length=30, choices=TASK_TYPE_CHOICES, verbose_name='任务类型')
    document = models.ForeignKey(RequirementDocument, on_delete=models.CASCADE, related_name='tasks',
                                 verbose_name='关联文档')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', verbose_name='状态')
    progress = models.PositiveIntegerField(default=0, verbose_name='进度百分比')
    result = models.JSONField(verbose_name='任务结果', null=True, blank=True)
    error_message = models.TextField(verbose_name='错误信息', blank=True)
    started_at = models.DateTimeField(null=True, blank=True, verbose_name='开始时间')
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name='完成时间')
    created_at = models.DateTimeField(default=timezone.now, verbose_name='创建时间')

    class Meta:
        db_table = 'analysis_tasks'
        verbose_name = '分析任务'
        verbose_name_plural = '分析任务'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.task_id} - {self.get_task_type_display()}"


class AIModelConfig(models.Model):
    """AI模型配置模型"""
    MODEL_CHOICES = [
        ('deepseek', 'DeepSeek'),
        ('qwen', '通义千问'),
        ('siliconflow', '硅基流动'),
        ('zhipu', '智谱'),
        ('ollama', 'Ollama (本地)'),
        ('other', '其他'),
    ]

    ROLE_CHOICES = [
        ('writer', '测试用例编写专家'),
        ('reviewer', '测试评审专家'),
        ('browser_use_text', 'Browser Use - 文本模式'),
        ('ui_self_heal', 'UI 自愈定位'),
    ]

    name = models.CharField(max_length=100, verbose_name='配置名称')
    model_type = models.CharField(max_length=20, choices=MODEL_CHOICES, verbose_name='模型类型')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, verbose_name='角色')
    api_key = EncryptedCharField(max_length=200, verbose_name='API Key', blank=True, null=True)
    base_url = models.URLField(verbose_name='API Base URL')
    model_name = models.CharField(max_length=100, verbose_name='模型名称')
    max_tokens = models.IntegerField(default=4096, verbose_name='最大Token数')
    temperature = models.FloatField(default=0.7, verbose_name='温度参数')
    top_p = models.FloatField(default=0.9, verbose_name='Top P参数')
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    created_by = models.ForeignKey(User, on_delete=models.CASCADE, verbose_name='创建者')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'ai_model_config'
        verbose_name = 'AI模型配置'
        verbose_name_plural = 'AI模型配置'
        # 同一个 role 最多一条 is_active=True（部分唯一索引）。
        # 历史数据可能已存在同 role 多条 active，迁移脚本会先去重再建索引。
        # 与 ViewSet.enable/create/update 的应用层互斥互为双保险（P0-3）。
        constraints = [
            models.UniqueConstraint(
                fields=['role'],
                condition=Q(is_active=True),
                name='uniq_aimodelconfig_active_per_role',
            ),
        ]

    def __str__(self):
        return f"{self.get_model_type_display()} - {self.get_role_display()}"

    @classmethod
    def get_active_config(cls, model_type: str, role: str):
        """获取活跃的配置"""
        return cls.objects.filter(
            model_type=model_type,
            role=role,
            is_active=True
        ).first()


class PromptConfig(models.Model):
    """提示词配置模型"""
    PROMPT_CHOICES = [
        ('writer', '用例编写提示词'),
        ('reviewer', '用例评审提示词'),
    ]

    name = models.CharField(max_length=100, verbose_name='配置名称')
    prompt_type = models.CharField(max_length=20, choices=PROMPT_CHOICES, verbose_name='提示词类型')
    content = models.TextField(verbose_name='提示词内容')
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    created_by = models.ForeignKey(User, on_delete=models.CASCADE, verbose_name='创建者')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'prompt_config'
        verbose_name = '提示词配置'
        verbose_name_plural = '提示词配置'

    def __str__(self):
        return f"{self.get_prompt_type_display()} - {self.name}"

    @classmethod
    def get_active_config(cls, prompt_type: str):
        """获取活跃的提示词配置"""
        return cls.objects.filter(
            prompt_type=prompt_type,
            is_active=True
        ).first()


class GenerationConfig(models.Model):
    """生成行为配置模型"""
    OUTPUT_MODE_CHOICES = [
        ('stream', '实时流式输出'),
        ('complete', '完整输出'),
    ]

    name = models.CharField(max_length=100, verbose_name='配置名称', default='默认生成配置')
    default_output_mode = models.CharField(
        max_length=10,
        choices=OUTPUT_MODE_CHOICES,
        default='stream',
        verbose_name='默认输出模式',
        help_text='测试用例生成的默认输出方式'
    )

    # 扩展配置字段
    enable_auto_review = models.BooleanField(
        default=True,
        verbose_name='启用AI评审和改进',
        help_text='生成完成后自动进行AI评审，并根据评审意见改进测试用例'
    )
    review_timeout = models.IntegerField(
        default=120,
        verbose_name='评审和改进超时时间（秒）',
        help_text='AI评审和改进的最大等待时间（总时长）'
    )

    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'generation_config'
        verbose_name = '生成行为配置'
        verbose_name_plural = '生成行为配置'

    def __str__(self):
        return self.name

    @classmethod
    def get_active_config(cls):
        """获取活跃的生成配置"""
        return cls.objects.filter(is_active=True).first()


class UiSelfHealConfig(models.Model):
    """UI 自愈定位全局配置（配置中心单例策略）"""
    name = models.CharField(max_length=100, default='默认自愈配置', verbose_name='配置名称')
    enable_self_heal = models.BooleanField(default=True, verbose_name='启用自愈定位',
                                          help_text='关闭后所有 UI 套件运行均不触发自愈重定位')
    max_self_heal_per_case = models.IntegerField(default=3, verbose_name='每用例自愈上限',
                                                help_text='单个用例内自愈重定位的最大次数（防掩盖真 bug）')
    llm_timeout = models.IntegerField(default=120, verbose_name='自愈 LLM 超时(秒)')
    llm_max_retries = models.IntegerField(default=2, verbose_name='自愈 LLM 最大重试',
                                          help_text='遇 429/超时/连接错误时的重试次数（不含首次）')
    llm_backoff_base = models.IntegerField(default=1, verbose_name='退避基数(秒)',
                                           help_text='指数退避基数：第 n 次重试等待 backoff_base * 2^(n-1) 秒')
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'ui_self_heal_config'
        verbose_name = 'UI 自愈定位配置'
        verbose_name_plural = 'UI 自愈定位配置'

    def __str__(self):
        return self.name

    @classmethod
    def get_active_config(cls):
        """获取活跃的自愈配置（对齐 GenerationConfig）"""
        return cls.objects.filter(is_active=True).first()

    @classmethod
    def get_effective(cls):
        """返回生效配置；无 DB 行时返回内存默认（保证安全回退）。

        注：本方法是相对 GenerationConfig 新增的一层——GenerationConfig 仅有
        get_active_config（无配置返回 None），由调用方自行兜底；本方案把兜底内聚进
        get_effective，避免各消费点重复写默认字典。
        """
        cfg = cls.get_active_config()
        if cfg:
            return cfg
        return cls(name='默认自愈配置', enable_self_heal=True, max_self_heal_per_case=3,
                   llm_timeout=120, llm_max_retries=2, llm_backoff_base=1)


class TestCaseGenerationTask(models.Model):
    """测试用例生成任务模型"""
    STATUS_CHOICES = [
        ('pending', '等待中'),
        ('generating', '生成中'),
        ('reviewing', '评审中'),
        ('revising', '改进中'),
        ('completed', '已完成'),
        ('failed', '失败'),
        ('cancelled', '已取消'),
    ]

    TASK_TYPE_CHOICES = [
        ('text', '文本需求'),
        ('ai_recognition', 'AI识别'),
    ]

    OUTPUT_MODE_CHOICES = [
        ('stream', '实时流式输出'),
        ('complete', '完整输出'),
    ]

    task_id = models.CharField(max_length=50, unique=True, verbose_name='任务ID')
    title = models.CharField(max_length=200, verbose_name='任务标题')
    task_type = models.CharField(max_length=20, choices=TASK_TYPE_CHOICES, default='text', verbose_name='任务类型')
    requirement_text = models.TextField(verbose_name='需求描述')
    ai_instruction = models.TextField(blank=True, verbose_name='AI指令')
    target_url = models.URLField(blank=True, verbose_name='目标URL')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', verbose_name='状态')
    progress = models.IntegerField(default=0, verbose_name='进度百分比')

    # 流式输出配置
    output_mode = models.CharField(
        max_length=10,
        choices=OUTPUT_MODE_CHOICES,
        default='stream',
        verbose_name='输出模式'
    )

    # 流式缓冲区和状态跟踪
    stream_buffer = models.TextField(blank=True, verbose_name='流式输出缓冲区')
    stream_position = models.IntegerField(default=0, verbose_name='流式输出位置')
    last_stream_update = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='最后流式更新时间'
    )

    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='generation_tasks',
        verbose_name='关联项目'
    )

    # 配置参数
    writer_model_config = models.ForeignKey(
        AIModelConfig, on_delete=models.SET_NULL, null=True,
        related_name='writer_tasks', verbose_name='编写模型配置'
    )
    reviewer_model_config = models.ForeignKey(
        AIModelConfig, on_delete=models.SET_NULL, null=True,
        related_name='reviewer_tasks', verbose_name='评审模型配置'
    )
    writer_prompt_config = models.ForeignKey(
        PromptConfig, on_delete=models.SET_NULL, null=True,
        related_name='writer_tasks', verbose_name='编写提示词配置'
    )
    reviewer_prompt_config = models.ForeignKey(
        PromptConfig, on_delete=models.SET_NULL, null=True,
        related_name='reviewer_tasks', verbose_name='评审提示词配置'
    )

    # 生成结果
    generated_test_cases = models.TextField(blank=True, verbose_name='生成的测试用例')
    review_feedback = models.TextField(blank=True, verbose_name='评审反馈')
    final_test_cases = models.TextField(blank=True, verbose_name='最终测试用例')

    # P2 增强：结构化评分与变更说明（best-effort 生成，失败为 None）
    review_scores = models.JSONField(null=True, blank=True, verbose_name='评审结构化评分')
    final_changes = models.JSONField(null=True, blank=True, verbose_name='用例变更说明')

    # 元数据
    generation_log = models.TextField(blank=True, verbose_name='生成日志')
    error_message = models.TextField(blank=True, verbose_name='错误信息')
    created_by = models.ForeignKey(User, on_delete=models.CASCADE, verbose_name='创建者')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name='完成时间')
    is_saved_to_records = models.BooleanField(default=False, verbose_name='是否已保存到记录')
    saved_at = models.DateTimeField(null=True, blank=True, verbose_name='保存到记录时间')

    class Meta:
        db_table = 'testcase_generation_task'
        verbose_name = '测试用例生成任务'
        verbose_name_plural = '测试用例生成任务'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.title} - {self.get_status_display()}"


class AIModelService:
    """AI模型服务类"""

    @staticmethod
    async def call_openai_compatible_api(
            config: AIModelConfig,
            messages: List[Dict[str, str]],
            max_tokens: int = None
    ) -> Dict[str, Any]:
        """
        调用OpenAI兼容格式的API

        Args:
            config: AI模型配置
            messages: 消息列表
            max_tokens: 可选的最大token数，如果不指定则使用config.max_tokens

        Returns:
            API响应字典
        """
        # SSRF 防护：校验 base_url（仅挡云元数据，允许自托管 LLM 等私网，review P2-4）
        validate_ssrf_url(config.base_url, allow_private=True)

        headers = {
            'Authorization': f'Bearer {config.api_key}',
            'Content-Type': 'application/json'
        }

        # 使用传入的max_tokens或默认使用config.max_tokens
        actual_max_tokens = max_tokens if max_tokens is not None else config.max_tokens

        data = {
            'model': config.model_name,
            'messages': messages,
            'max_tokens': actual_max_tokens,
            'temperature': config.temperature,
            'top_p': config.top_p,
            'stream': False
        }

        # 确保base_url不以/结尾
        base_url = config.base_url.rstrip('/')
        # 如果用户没有输入完整的/chat/completions路径，尝试智能补全
        if not base_url.endswith('/chat/completions'):
            # 检查是否已经包含版本号（如v1, v4等）
            import re
            version_match = re.search(r'/v(\d+)/?$', base_url)
            if version_match:
                # 如果已经以版本号结尾（如/v1, /v4），直接添加/chat/completions
                url = f"{base_url}/chat/completions"
            else:
                # 默认假设是根路径，尝试添加 v1/chat/completions
                # 但对于某些API（如DeepSeek），base_url可能已经是 https://api.deepseek.com
                url = f"{base_url}/v1/chat/completions"
        else:
            url = base_url

        logger.info(f"=== API调用详情 ===")
        logger.info(f"原始base_url: {config.base_url}")
        logger.info(f"最终请求URL: {url}")
        logger.info(f"模型名称: {config.model_name}")
        logger.info(f"请求参数: max_tokens={actual_max_tokens}, temperature={config.temperature}, top_p={config.top_p}")

        # 智谱等供应商对长 prompt / 高频调用会触发限流（HTTP 429）或临时 5xx，
        # 这里做指数退避重试：429/403/5xx/超时/网络错可重试；其余 4xx（401/400 等）
        # 属于不可恢复错误，立即抛出。重试尊重 429 响应的 Retry-After 头。
        # 所有 LLM 调用（writer / reviewer / browser_use_text / 需求分析）共享此逻辑。
        #
        # ⚠️ 403 必须重试（2026-10-16 事故）：自建 new-api 类网关在**上游渠道全部饱和**
        # 时返回的是 403（body 写「当前分组上游负载已饱和」），这是瞬时容量问题，
        # 与「密钥无效」性质完全不同（后者网关回 401）。此前把 403 归入「不可恢复」
        # 直接抛出，导致 ai_explore 与后续 LLM 阶段被同一个饱和窗口打死。
        # 代价有界：即便是真·权限 403，也只多耗至多 ~62s 退避即抛出同一错误。
        MAX_RETRIES = 5
        attempt = 0
        while True:
            try:
                # 增加HTTP超时时间到900秒（15分钟），支持大文档生成
                # 禁用HTTP/2，使用HTTP/1.1以提高兼容性
                # 显式设置所有超时参数，避免默认的连接超时导致请求失败
                timeout_config = httpx.Timeout(
                    connect=60.0,  # 连接超时：60秒
                    read=900.0,  # 读取超时：900秒（15分钟）
                    write=60.0,  # 写入超时：60秒
                    pool=60.0  # 连接池超时：60秒
                )
                async with httpx.AsyncClient(timeout=timeout_config, http2=False) as client:
                    logger.info(f"发送POST请求到: {url}")
                    response = await client.post(
                        url,
                        headers=headers,
                        json=data
                    )

                    logger.info(f"收到响应: status_code={response.status_code}")

                    if response.status_code != 200:
                        error_detail = response.text
                        # 截断 body 防止日志过大（限流时 body 仍含有用错误码）
                        logger.error(f"API调用返回错误: Status={response.status_code}, Body={error_detail[:500]}")

                    response.raise_for_status()
                    result = response.json()
                    logger.info(f"API调用成功，响应内容: {str(result)[:200]}...")
                    return result
            except httpx.HTTPStatusError as e:
                provider_name = config.get_model_type_display()
                status = e.response.status_code
                error_msg = f"{provider_name} API返回错误 {status}: {e.response.text}"
                logger.error(error_msg)
                # 429 限流 / 403 网关上游饱和 / 5xx 服务端错误：可重试
                if (status in (429, 403) or 500 <= status < 600) and attempt < MAX_RETRIES:
                    backoff = 2.0 * (2 ** attempt)  # 2,4,8,16,32s
                    retry_after = e.response.headers.get('Retry-After')
                    if retry_after:
                        try:
                            backoff = max(backoff, float(retry_after))
                        except (ValueError, TypeError):
                            pass
                    backoff = min(backoff, 60.0)  # 单次封顶 60s
                    logger.warning(
                        f"LLM 调用遇 {status}（限流/服务端错误），{backoff:.0f}s 后第 "
                        f"{attempt + 2} 次重试（已重试 {attempt + 1}/{MAX_RETRIES}）"
                    )
                    await asyncio.sleep(backoff)
                    attempt += 1
                    continue
                raise Exception(error_msg)
            except httpx.TimeoutException as e:
                provider_name = config.get_model_type_display()
                logger.error(f"{provider_name} API请求超时: {repr(e)}")
                if attempt < MAX_RETRIES:
                    backoff = min(2.0 * (2 ** attempt), 60.0)
                    logger.warning(
                        f"LLM 调用超时，{backoff:.0f}s 后第 {attempt + 2} 次重试"
                        f"（已重试 {attempt + 1}/{MAX_RETRIES}）"
                    )
                    await asyncio.sleep(backoff)
                    attempt += 1
                    continue
                raise Exception(f"{provider_name} API请求超时，请稍后再试或检查网络连接")
            except Exception as e:
                provider_name = config.get_model_type_display()
                # Use repr(e) to capture the full exception type and message, especially if str(e) is empty
                logger.error(f"{provider_name} API调用失败: {repr(e)}")
                raise Exception(f"{provider_name} API调用失败: {str(e) or repr(e)}")

    @staticmethod
    async def call_openai_compatible_api_stream(
            config: AIModelConfig,
            messages: List[Dict[str, str]],
            callback=None,
            max_tokens: int = None,
            usage_holder: Dict[str, Any] = None
    ) -> AsyncIterator[str]:
        """
        流式调用OpenAI兼容格式的API，支持自动续写

        Args:
            usage_holder: 可选的可变字典，用于累积本次（含自动续写）调用的 token 用量。
                          形如 {'prompt_tokens':0,'completion_tokens':0,'total_tokens':0}，
                          函数内部累加末段 chunk 携带的 usage。
        """
        # SSRF 防护：校验 base_url（仅挡云元数据，允许自托管 LLM 等私网，review P2-4）
        validate_ssrf_url(config.base_url, allow_private=True)

        headers = {
            'Authorization': f'Bearer {config.api_key}',
            'Content-Type': 'application/json'
        }

        # 使用传入的max_tokens或默认使用config.max_tokens
        actual_max_tokens = max_tokens if max_tokens is not None else config.max_tokens

        # 确保base_url不以/结尾
        base_url = config.base_url.rstrip('/')
        if not base_url.endswith('/chat/completions'):
            # 检查是否已经包含版本号（如v1, v4等）
            import re
            version_match = re.search(r'/v(\d+)/?$', base_url)
            if version_match:
                # 如果已经以版本号结尾（如/v1, /v4），直接添加/chat/completions
                url = f"{base_url}/chat/completions"
            else:
                # 默认假设是根路径，尝试添加 v1/chat/completions
                url = f"{base_url}/v1/chat/completions"
        else:
            url = base_url

        # 续写控制
        current_messages = list(messages)  # 浅拷贝
        continuation_count = 0
        MAX_CONTINUATIONS = 5  # 最大续写次数，防止死循环

        # HTTP 层重试（2026-10-16 补齐）：流式路径原先对网关抖动零容忍——非流式版
        # 有 429/403/5xx 指数退避，流式版一个都没有，导致流水线的需求分析/用例生成
        # 阶段被同一个网关饱和窗口直接打死。重试只在**本轮尚未收到任何 chunk**时进行
        # （403/429/5xx 都发生在响应头阶段，此时还没 yield 过内容），因此不会出现
        # "调用方收到重复内容"。与续写配额（MAX_CONTINUATIONS）相互独立计数。
        MAX_RETRIES = 5
        http_attempt = 0

        while continuation_count <= MAX_CONTINUATIONS:
            data = {
                'model': config.model_name,
                'messages': current_messages,
                'max_tokens': actual_max_tokens,
                'temperature': config.temperature,
                'top_p': config.top_p,
                'stream': True,
                # 让流式末段 chunk 携带 usage（OpenAI 兼容接口标准做法）
                'stream_options': {'include_usage': True}
            }

            logger.info(f"发起流式请求 (第{continuation_count + 1}次), messages数量: {len(current_messages)}")

            chunk_content_buffer = ""  # 本次请求生成的完整内容缓存
            finish_reason = None

            try:
                # 显式设置所有超时参数
                timeout_config = httpx.Timeout(
                    connect=60.0,  # 连接超时：60秒
                    read=900.0,  # 读取超时：900秒（15分钟）
                    write=60.0,  # 写入超时：60秒
                    pool=60.0  # 连接池超时：60秒
                )
                async with httpx.AsyncClient(timeout=timeout_config, http2=False) as client:
                    async with client.stream('POST', url, headers=headers, json=data) as response:
                        if response.status_code != 200:
                            error_detail = await response.aread()
                            error_msg = error_detail.decode('utf-8', 'replace')
                            status = response.status_code
                            logger.error(
                                f"流式API调用返回错误: Status={status}, Body={error_msg[:500]}")
                            # 403（网关上游饱和）/ 429（限流）/ 5xx 属瞬时容量问题，
                            # 与非流式版保持同一判定（见 call_openai_compatible_api）。
                            if (status in (429, 403) or 500 <= status < 600) \
                                    and http_attempt < MAX_RETRIES:
                                backoff = min(2.0 * (2 ** http_attempt), 60.0)
                                retry_after = response.headers.get('Retry-After')
                                if retry_after:
                                    try:
                                        backoff = max(backoff, float(retry_after))
                                    except (ValueError, TypeError):
                                        pass
                                logger.warning(
                                    f"流式调用遇 {status}（限流/网关饱和），{backoff:.0f}s 后第 "
                                    f"{http_attempt + 2} 次重试（已重试 {http_attempt + 1}/{MAX_RETRIES}）"
                                )
                                await asyncio.sleep(backoff)
                                http_attempt += 1
                                continue
                            raise Exception(
                                f"流式 API 调用返回错误 {status}: {error_msg[:500]}")

                        async for line in response.aiter_lines():
                            if not line.strip():
                                continue

                            if line.startswith('data: '):
                                data_str = line[6:]
                                if data_str.strip() == '[DONE]':
                                    break

                                try:
                                    chunk_data = json.loads(data_str)
                                    # 采集 usage（流式末段 chunk 携带，需 include_usage）
                                    # 自动续写多轮时：prompt 含全部历史会被重复发送，故
                                    # prompt_tokens 取各轮最大值（最终轮即完整上下文），
                                    # completion_tokens 跨轮求和（每轮产出新 token），
                                    # total 由二者重算，避免跨轮重复累加导致高估。
                                    if usage_holder is not None:
                                        chunk_usage = chunk_data.get('usage')
                                        if chunk_usage:
                                            usage_holder['prompt_tokens'] = max(
                                                usage_holder.get('prompt_tokens', 0),
                                                chunk_usage.get('prompt_tokens', 0),
                                            )
                                            usage_holder['completion_tokens'] = (
                                                usage_holder.get('completion_tokens', 0)
                                                + chunk_usage.get('completion_tokens', 0)
                                            )
                                            usage_holder['total_tokens'] = (
                                                usage_holder.get('prompt_tokens', 0)
                                                + usage_holder.get('completion_tokens', 0)
                                            )
                                    if 'choices' in chunk_data and len(chunk_data['choices']) > 0:
                                        choice = chunk_data['choices'][0]
                                        delta = choice.get('delta', {})
                                        finish_reason = choice.get('finish_reason', None)
                                        content = delta.get('content', '')

                                        if content:
                                            chunk_content_buffer += content
                                            if callback:
                                                await callback(content)
                                            yield content

                                        # 如果在中途就收到了finish_reason（有些流式实现会在最后一条数据带上finish_reason）
                                        if finish_reason:
                                            pass

                                except json.JSONDecodeError:
                                    continue

                # 本次请求结束（成功读到流尾）：重置 HTTP 重试计数，
                # 让续写轮拥有独立的重试配额。
                http_attempt = 0
                # 检查 finish_reason
                if finish_reason == 'length':
                    logger.warning(
                        f"检测到生成被截断 (finish_reason='length')，准备自动续写。当前已续写 {continuation_count} 次。")
                    continuation_count += 1

                    # 将本次生成的内容作为 assistant 回复加入历史
                    # 注意：如果之前已经有assistant消息，需要追加内容而不是新增消息
                    if current_messages[-1]['role'] == 'assistant':
                        current_messages[-1]['content'] += chunk_content_buffer
                    else:
                        current_messages.append({"role": "assistant", "content": chunk_content_buffer})

                    # 只有当上一条不是user的续写指令时，才添加新的user指令
                    # 防止多次续写时堆叠重复的 user 指令
                    if current_messages[-1]['role'] != 'user':
                        current_messages.append(
                            {"role": "user", "content": "请继续输出剩余的内容，不要重复已输出的部分，紧接着上文继续。"})

                    # 发送换行符以分隔续写内容（可选，视模型而定，通常不需要，但为了保险）
                    # yield "\n"
                    continue
                else:
                    logger.info(f"流式生成正常结束 (finish_reason={finish_reason})")
                    break

            except httpx.RemoteProtocolError as e:
                # API 瞬时断连（peer closed connection）：将已收到内容视为截断，自动续写
                logger.warning(
                    f"流式连接中断 ({e})，已收到 {len(chunk_content_buffer)} 字符，"
                    f"尝试作为截断续写 (第 {continuation_count} 次续写)。"
                )
                if chunk_content_buffer:
                    if current_messages[-1]['role'] == 'assistant':
                        current_messages[-1]['content'] += chunk_content_buffer
                    else:
                        current_messages.append({"role": "assistant", "content": chunk_content_buffer})
                    if current_messages[-1]['role'] != 'user':
                        current_messages.append(
                            {"role": "user", "content": "请继续输出剩余的内容，不要重复已输出的部分，紧接着上文继续。"})
                continuation_count += 1
                continue

            except Exception as e:
                logger.error(f"流式请求异常: {e}")
                # 如果是超时或其他网络错误，可能需要重试机制，这里暂时直接抛出
                raise e

    @staticmethod
    async def generate_test_cases(task: TestCaseGenerationTask) -> str:
        """生成测试用例"""
        writer_prompt = task.writer_prompt_config.content

        # 构建更明确的用户提示，采用思维链(CoT)引导和细粒度拆分策略
        user_message = (
            f"请深入分析以下需求文档，并设计高覆盖率的测试用例。\n\n"
            f"【生成指令】\n"
            f"1. **数量原则**：请根据需求内容的实际复杂度，自动决定生成用例的数量。务必覆盖所有功能点、异常场景和边界条件，不设数量上限，应写尽写。\n"
            f"2. **深度遍历策略**：\n"
            f"   - 请按文档结构逐章节分析，不要遗漏末尾的功能点。\n"
            f"   - 对每个功能点，必须设计：1个正常场景 + 2-3个异常/边界场景。\n"
            f"3. **拒绝合并**：严禁将多个验证点合并在一条用例中。例如'验证输入框'应拆分为'输入为空'、'输入超长'、'输入特殊字符'等独立用例。\n"
            f"4. **场景扩展库**：\n"
            f"   - 数据完整性（必填项、默认值、数据类型）\n"
            f"   - 业务逻辑约束（状态流转、权限控制、重复操作）\n"
            f"   - 外部接口异常（超时、断网、返回错误）\n"
            f"   - UI交互体验（提示文案、跳转逻辑、防误触）\n"
            f"5. **⚠️ 输出顺序要求（必须严格执行）**：\n"
            f"   - **必须按用例编号从小到大的顺序输出**（如：001, 002, 003...或LOGIN_001, LOGIN_002, LOGIN_003...）\n"
            f"   - **绝对不能跳号、重复或乱序输出**\n"
            f"   - **编号必须连续，中间不能有遗漏**\n"
            f"   - **所有用例必须一次性完整输出，不能中断**\n"
            rf"6. **⚠️ 特殊字符处理（关键）**：\n"
            rf"   - **如果在表格内容（如操作步骤、预期结果）中出现管道符 '|'，请使用HTML实体 '&#124;' 代替**。\n"
            rf"   - **绝对不要使用反斜杠转义（如 '\|'），这会导致输出混乱**。\n"
            rf"   - 示例：应输入 'a&#124;b' 而不是 'a|b' 或 'a\|b'。\n\n"
            f"【需求文档内容】\n{task.requirement_text}"
        )

        messages = [
            {"role": "system", "content": writer_prompt},
            {"role": "user", "content": user_message}
        ]

        # 所有支持的模型都使用兼容OpenAI的接口
        # 使用配置的max_tokens，不硬编码限制
        response = await AIModelService.call_openai_compatible_api(
            task.writer_model_config,
            messages
            # 不再硬编码max_tokens，使用配置文件中的值（如32000）
        )

        return response['choices'][0]['message']['content']

    @staticmethod
    async def review_test_cases(task: TestCaseGenerationTask, test_cases: str) -> str:
        """评审测试用例"""
        try:
            reviewer_prompt = task.reviewer_prompt_config.content

            # 增强的评审指令
            user_message = (
                f"请对以下生成的测试用例进行严格的专家级评审。\n\n"
                f"【评审重点】\n"
                f"1. **覆盖率漏洞**：请仔细比对用例集是否覆盖了常见的异常场景（如断网、超时、数据冲突）和边界条件。\n"
                f"2. **逻辑严密性**：检查预期结果是否具体、可验证（例如'提示错误'是不够的，需说明具体错误码或文案）。\n"
                f"3. **冗余检查**：指出是否有重复或无效的用例。\n\n"
                f"【待评审用例】\n{test_cases}\n\n"
                f"【输出格式要求】\n"
                f"请输出一份包含评分、问题列表和改进建议的详细评审报告。"
                f"**重要**：输出格式要求紧凑，不要在段落之间添加多余的空行，每个问题点之间用单空行分隔即可，用例展示仍为markdown形式。"
            )

            messages = [
                {"role": "system", "content": reviewer_prompt},
                {"role": "user", "content": user_message}
            ]

            # 所有支持的模型都使用兼容OpenAI的接口
            response = await AIModelService.call_openai_compatible_api(task.reviewer_model_config, messages)

            return response['choices'][0]['message']['content']
        except Exception as e:
            logger.error(f"评审测试用例时出错: {e}")
            # 返回一个默认的评审结果
            return f"评审过程中出现错误: {str(e)}\n\n建议：测试用例结构完整，可以使用。"

    @staticmethod
    async def generate_test_cases_stream(
            task: TestCaseGenerationTask,
            callback=None,
            usage_holder: Dict[str, Any] = None
    ) -> str:
        """
        流式生成测试用例

        Args:
            task: 生成任务对象
            callback: 可选的回调函数，每收到一个chunk就调用，用于实时保存到数据库
            usage_holder: 可选的可变字典，用于累积本次调用的 token 用量

        Returns:
            str: 完整的测试用例内容
        """
        writer_prompt = task.writer_prompt_config.content

        # 构建用户提示
        user_message = (
            f"请深入分析以下需求文档，并设计高覆盖率的测试用例。\n\n"
            f"【生成指令】\n"
            f"1. **数量原则**：请根据需求内容的实际复杂度，自动决定生成用例的数量。务必覆盖所有功能点、异常场景和边界条件，不设数量上限，应写尽写。\n"
            f"2. **深度遍历策略**：\n"
            f"   - 请按文档结构逐章节分析，不要遗漏末尾的功能点。\n"
            f"   - 对每个功能点，必须设计：1个正常场景 + 2-3个异常/边界场景。\n"
            f"3. **拒绝合并**：严禁将多个验证点合并在一条用例中。例如'验证输入框'应拆分为'输入为空'、'输入超长'、'输入特殊字符'等独立用例。\n"
            f"4. **场景扩展库**：\n"
            f"   - 数据完整性（必填项、默认值、数据类型）\n"
            f"   - 业务逻辑约束（状态流转、权限控制、重复操作）\n"
            f"   - 外部接口异常（超时、断网、返回错误）\n"
            f"   - UI交互体验（提示文案、跳转逻辑、防误触）\n"
            f"5. **⚠️ 输出顺序要求（必须严格执行）**：\n"
            f"   - **必须按用例编号从小到大的顺序输出**（如：001, 002, 003...或LOGIN_001, LOGIN_002, LOGIN_003...）\n"
            f"   - **绝对不能跳号、重复或乱序输出**\n"
            f"   - **编号必须连续，中间不能有遗漏**\n"
            f"   - **所有用例必须一次性完整输出，不能中断**\n"
            rf"6. **⚠️ 特殊字符处理（关键）**：\n"
            rf"   - **如果在表格内容（如操作步骤、预期结果）中出现管道符 '|'，请使用HTML实体 '&#124;' 代替**。\n"
            rf"   - **绝对不要使用反斜杠转义（如 '\|'），这会导致输出混乱**。\n"
            rf"   - 示例：应输入 'a&#124;b' 而不是 'a|b' 或 'a\|b'。\n\n"
            f"【需求文档内容】\n{task.requirement_text}"
        )

        messages = [
            {"role": "system", "content": writer_prompt},
            {"role": "user", "content": user_message}
        ]

        # 流式调用API，确保正确关闭生成器
        # 使用配置的max_tokens，不硬编码限制
        generator = AIModelService.call_openai_compatible_api_stream(
            task.writer_model_config,
            messages,
            callback=callback,
            usage_holder=usage_holder
            # 不再硬编码max_tokens，使用配置文件中的值（如32000）
        )

        full_content = ""
        chunk_count = 0
        try:
            async for chunk in generator:
                full_content += chunk
                chunk_count += 1
        except Exception as e:
            logger.error(f"流式生成测试用例时出错: {e}")
            raise
        finally:
            # 确保生成器被正确关闭
            try:
                await generator.aclose()
            except Exception as close_error:
                logger.warning(f"关闭generator时出错: {close_error}")

        logger.info(f"流式生成完成: 总chunk数={chunk_count}, 总字符数={len(full_content)}")

        # 统计生成的用例数量
        case_count = full_content.count('TC-') + full_content.count('TEST-') + full_content.count('测试用例')
        logger.info(f"生成用例统计: 约检测到{case_count}个用例编号标记")

        return full_content

    @staticmethod
    async def review_test_cases_stream(
            task: TestCaseGenerationTask,
            test_cases: str,
            callback=None,
            usage_holder: Dict[str, Any] = None
    ) -> str:
        """
        流式评审测试用例

        Args:
            task: 生成任务对象
            test_cases: 待评审的测试用例
            callback: 可选的回调函数，每收到一个chunk就调用
            usage_holder: 可选的可变字典，用于累积本次调用的 token 用量

        Returns:
            str: 完整的评审反馈
        """
        reviewer_prompt = task.reviewer_prompt_config.content

        # 增强的评审指令
        user_message = (
            f"请对以下生成的测试用例进行严格的专家级评审。\n\n"
            f"【评审重点】\n"
            f"1. **覆盖率漏洞**：请仔细比对用例集是否覆盖了常见的异常场景（如断网、超时、数据冲突）和边界条件。\n"
            f"2. **逻辑严密性**：检查预期结果是否具体、可验证（例如'提示错误'是不够的，需说明具体错误码或文案）。\n"
            f"3. **冗余检查**：指出是否有重复或无效的用例。\n\n"
            f"【待评审用例】\n{test_cases}\n\n"
            f"【输出格式要求】\n"
            f"请输出一份包含评分、问题列表和改进建议的详细评审报告。"
            f"**重要**：输出格式要求紧凑，不要在段落之间添加多余的空行，每个问题点之间用单空行分隔即可，用例展示仍为markdown形式。"
        )

        messages = [
            {"role": "system", "content": reviewer_prompt},
            {"role": "user", "content": user_message}
        ]

        # 流式调用API，确保正确关闭生成器
        generator = AIModelService.call_openai_compatible_api_stream(
            task.reviewer_model_config,
            messages,
            callback=callback,
            usage_holder=usage_holder
        )

        full_content = ""
        chunk_count = 0
        try:
            async for chunk in generator:
                full_content += chunk
                chunk_count += 1
        except Exception as e:
            logger.error(f"流式评审测试用例时出错: {e}")
            return f"评审过程中出现错误: {str(e)}\n\n建议：测试用例结构完整，可以使用。"
        finally:
            # 确保生成器被正确关闭
            try:
                await generator.aclose()
            except Exception as close_error:
                logger.warning(f"关闭generator时出错: {close_error}")

        logger.info(f"流式评审完成: 总chunk数={chunk_count}, 总字符数={len(full_content)}")
        return full_content

    @staticmethod
    async def generate_test_cases_from_page_content(
            task: TestCaseGenerationTask,
            page_content: str,
            instruction: str,
            callback=None,
            usage_holder: Dict[str, Any] = None
    ) -> str:
        """
        基于页面内容生成测试用例

        Args:
            task: 生成任务对象
            page_content: 页面内容
            instruction: AI指令
            callback: 可选的回调函数，每收到一个chunk就调用
            usage_holder: 可选的可变字典，用于累积本次调用的 token 用量

        Returns:
            str: 生成的测试用例内容
        """
        writer_prompt = task.writer_prompt_config.content

        # 构建用户提示，引导AI基于页面内容生成测试用例
        user_message = (
            f"请基于以下页面内容和指令生成测试用例。\n\n"
            f"【AI指令】\n{instruction}\n\n"
            f"【页面内容】\n{page_content}\n\n"
            f"【生成指令】\n"
            f"1. **分析页面结构**：识别页面中的关键元素、交互点和功能模块\n"
            f"2. **生成测试用例**：根据页面内容和指令，生成覆盖所有功能点的测试用例\n"
            f"3. **覆盖场景**：包括正常场景、异常场景和边界条件\n"
            f"4. **输出格式**：使用标准的测试用例格式，包含用例编号、标题、前置条件、测试步骤、预期结果\n"
            f"5. **⚠️ 输出顺序要求（必须严格执行）**：\n"
            f"   - **必须按用例编号从小到大的顺序输出**（如：001, 002, 003...或LOGIN_001, LOGIN_002, LOGIN_003...）\n"
            f"   - **绝对不能跳号、重复或乱序输出**\n"
            f"   - **编号必须连续，中间不能有遗漏**\n"
            f"   - **所有用例必须一次性完整输出，不能中断**\n"
            rf"6. **⚠️ 特殊字符处理（关键）**：\n"
            rf"   - **如果在表格内容（如操作步骤、预期结果）中出现管道符 '|'，请使用HTML实体 '&#124;' 代替**。\n"
            rf"   - **绝对不要使用反斜杠转义（如 '\|'），这会导致输出混乱**。\n"
            rf"   - 示例：应输入 'a&#124;b' 而不是 'a|b' 或 'a\|b'。\n"
            f"7. **⚠️ 用例数量要求（关键）**：\n"
            f"   - 按页面内容中出现的每个业务模块/功能区域分别设计用例，每个模块至少 8 条，"
            f"覆盖增删改查、列表查询、校验、边界与异常场景；\n"
            f"   - 页面内容涉及的模块越多，用例总量必须相应增加：总量不少于（模块数 × 8）条；\n"
            f"   - 禁止只针对 1-2 个模块输出少量用例；如果你判断页面内容不足以支撑该数量，"
            f"请输出当前内容能支撑的最大数量，并在正文末尾追加一行"
            f"【覆盖不足说明：缺少 XX 模块的页面信息】。\n"
        )

        messages = [
            {"role": "system", "content": writer_prompt},
            {"role": "user", "content": user_message}
        ]

        # 流式调用API，确保正确关闭生成器
        generator = AIModelService.call_openai_compatible_api_stream(
            task.writer_model_config,
            messages,
            callback=callback,
            usage_holder=usage_holder
        )

        full_content = ""
        chunk_count = 0
        try:
            async for chunk in generator:
                full_content += chunk
                chunk_count += 1
        except Exception as e:
            logger.error(f"流式生成测试用例时出错: {e}")
            raise
        finally:
            # 确保生成器被正确关闭
            try:
                await generator.aclose()
            except Exception as close_error:
                logger.warning(f"关闭generator时出错: {close_error}")

        logger.info(f"基于页面内容生成测试用例完成: 总chunk数={chunk_count}, 总字符数={len(full_content)}")

        return full_content

    @staticmethod
    async def revise_test_cases_based_on_review(
            task: TestCaseGenerationTask,
            original_test_cases: str,
            review_feedback: str,
            callback=None,
            usage_holder: Dict[str, Any] = None
    ) -> str:
        """
        根据评审意见改进测试用例

        Args:
            task: 生成任务对象
            original_test_cases: 原始生成的测试用例
            review_feedback: AI评审意见
            callback: 可选的回调函数，每收到一个chunk就调用
            usage_holder: 可选的可变字典，用于累积本次调用的 token 用量

        Returns:
            str: 改进后的测试用例
        """
        writer_prompt = task.writer_prompt_config.content

        # 构建改进指令
        user_message = (
            f"请根据以下专家评审意见，改进和完善测试用例。\n\n"
            f"【原始测试用例】\n{original_test_cases}\n\n"
            f"【评审意见】\n{review_feedback}\n\n"
            f"【改进要求】\n"
            f"1. 严格根据评审意见指出的问题进行修改\n"
            f"2. 补充缺失的测试场景\n"
            f"3. 修正不合理的预期结果\n"
            f"4. 删除冗余的测试用例\n"
            f"5. 保持测试用例的格式规范\n"
            f"6. **加粗标记规则（必须严格执行）**：\n"
            f"   **6.1 新增测试用例**：对整个新增的测试用例进行加粗\n"
            f"   - 示例：**TC-004 测试用例标题**\\n**测试步骤：**\\n**1. 步骤内容**\\n**预期结果：**\\n**2. 预期内容**\n"
            f"   - 注意：新增用例的编号、标题、步骤、预期结果等所有内容都要加粗\n"
            f"   **6.2 修改现有用例**：只对被修改的具体部分进行加粗\n"
            f"   - 修改标题：**TC-001 修改后的新标题**（其他内容保持原样）\n"
            f"   - 修改步骤：1. 原步骤\\n2. **修改后的步骤内容**（只有步骤2加粗）\n"
            f"   - 修改预期结果：预期结果：**修改后的预期内容**（只有预期内容加粗）\n"
            f"   - 新增步骤：1. 原步骤\\n**2. 新增的步骤内容**（新增的步骤整体加粗）\n"
            f"   **6.3 注意事项**：\n"
            f"   - 未修改的部分不要加粗\n"
            f"   - 原始测试用例中已经存在的用例，如果没有改动就不要加粗\n"
            f"   - 只有根据评审意见新增或修改的部分才需要加粗\n"
            f"7. **⚠️ 输出顺序要求（必须严格执行）**：\n"
            f"   - **必须按用例编号从小到大的顺序输出**（如：001, 002, 003...或LOGIN_001, LOGIN_002, LOGIN_003...）\n"
            f"   - **绝对不能跳号、重复或乱序输出**\n"
            f"   - **编号必须连续，中间不能有遗漏**\n"
            f"   - **所有用例必须一次性完整输出，不能中断**\n"
            f"8. **必须输出完整**：请确保输出所有改进后的测试用例，不要因为篇幅原因省略任何用例，"
            f"即使是第30条、第40条甚至更多的用例，也必须完整输出。\n"
            f"9. **测试用例编号规则**：新增的测试用例必须按照原有编号规则继续编号（例如原最后一个用例是TC-003，新增的第一个用例应该是TC-004），"
            f"绝不能使用'新增'、'用例1'等作为编号，必须是正式的测试用例编号。\n"
            rf"10. **⚠️ 特殊字符处理（关键）**：\n"
            rf"   - **如果在表格内容（如操作步骤、预期结果）中出现管道符 '|'，请使用HTML实体 '&#124;' 代替**。\n"
            rf"   - **绝对不要使用反斜杠转义（如 '\|'），这会导致输出混乱**。\n"
            rf"   - 示例：应输入 'a&#124;b' 而不是 'a|b' 或 'a\|b'。\n\n"
            f"请直接输出改进后的完整测试用例，不要包含任何说明性文字。"
        )

        messages = [
            {"role": "system", "content": writer_prompt},
            {"role": "user", "content": user_message}
        ]

        # 流式调用API，确保正确关闭生成器
        # 使用配置的max_tokens，不硬编码限制
        generator = AIModelService.call_openai_compatible_api_stream(
            task.writer_model_config,
            messages,
            callback=callback,
            usage_holder=usage_holder
            # 不再硬编码max_tokens，使用配置文件中的值（如32000）
        )

        full_content = ""
        chunk_count = 0
        try:
            async for chunk in generator:
                full_content += chunk
                chunk_count += 1
        except Exception as e:
            logger.error(f"根据评审意见改进测试用例时出错: {e}")
            # 改进失败时返回原始用例
            return original_test_cases
        finally:
            # 确保生成器被正确关闭
            try:
                await generator.aclose()
            except Exception as close_error:
                logger.warning(f"关闭generator时出错: {close_error}")

        logger.info(f"流式改进完成: 总chunk数={chunk_count}, 总字符数={len(full_content)}")

        # 统计改进后的用例数量
        case_count = full_content.count('TC-') + full_content.count('**TC-') + full_content.count('测试用例')
        logger.info(f"改进用例统计: 约检测到{case_count}个用例编号标记")

        return full_content

    @staticmethod
    def sort_test_cases_by_id(test_cases_content: str) -> str:
        """
        按照测试用例编号排序测试用例内容

        Args:
            test_cases_content: 测试用例内容（字符串）

        Returns:
            str: 排序后的测试用例内容
        """
        if not test_cases_content:
            return test_cases_content

        import re

        # 按行分割内容
        lines = test_cases_content.split('\n')

        # 识别用例块：每个用例从包含编号的行开始
        # 支持多种编号格式：TC-001, TC001, TEST-001, 测试用例1, 1. 等
        case_pattern = re.compile(r'^(#{1,6}\s+)?(?:TC[-_]?\d+|TEST[-_]?\d+|测试用例\d+|\d+[\.\、]\s*[:：]?\s*\S+)',
                                  re.IGNORECASE | re.MULTILINE)

        # 找到所有用例块的起始位置
        case_starts = []
        for i, line in enumerate(lines):
            if case_pattern.match(line):
                case_starts.append(i)

        # 如果没有找到编号，返回原内容
        if len(case_starts) < 2:
            logger.info(f"未检测到足够的用例编号（只找到{len(case_starts)}个），保持原顺序")
            return test_cases_content

        # 提取每个用例块
        case_blocks = []
        for i in range(len(case_starts)):
            start = case_starts[i]
            # 下一个用例的开始位置，或者文件末尾
            end = case_starts[i + 1] if i + 1 < len(case_starts) else len(lines)
            block_lines = lines[start:end]
            block_content = '\n'.join(block_lines)
            case_blocks.append({
                'start': start,
                'content': block_content,
                'first_line': block_lines[0] if block_lines else ''
            })

        # 提取编号用于排序
        def extract_case_id(block):
            first_line = block['first_line']
            # 尝试匹配各种编号格式
            # TC-001, TC001, TEST-001, 测试用例1, 1. xxx 等
            match = re.search(r'(?:TC[-_]?|TEST[-_]?|测试用例)?(\d+)', first_line, re.IGNORECASE)
            if match:
                return int(match.group(1))
            return 0

        # 按编号排序
        try:
            case_blocks.sort(key=extract_case_id)
            logger.info(f"成功对{len(case_blocks)}个测试用例按编号排序")
        except Exception as e:
            logger.warning(f"排序失败: {e}，保持原顺序")

        # 重新组合内容
        sorted_content = '\n'.join([block['content'] for block in case_blocks])

        return sorted_content

    @staticmethod
    def fix_incomplete_last_case(test_cases_content: str) -> str:
        """
        检测并修复不完整的最后一条测试用例

        Args:
            test_cases_content: 测试用例内容

        Returns:
            str: 修复后的测试用例内容
        """
        if not test_cases_content:
            return test_cases_content

        lines = test_cases_content.split('\n')

        # 检查最后几行，找到最后一个表格行
        table_lines = []
        for i in range(len(lines) - 1, -1, -1):
            line = lines[i].strip()
            if line.startswith('|') and line.endswith('|'):
                table_lines.insert(0, (i, line))
                # 只检查最后10行
                if len(table_lines) >= 10:
                    break

        if not table_lines:
            return test_cases_content

        # 检查最后一个表格行是否完整（应该有7个|，即7列）
        last_line_index, last_line = table_lines[-1]
        column_count = last_line.count('|')

        # 正常的表格应该有7个|（开头+结尾+5个分隔符）
        if column_count < 7:
            logger.warning(f"检测到最后一条用例不完整: 只有{column_count}列，应该是7列")
            # 删除不完整的最后一条用例
            # 找到完整的上一条用例
            for i in range(len(table_lines) - 2, -1, -1):
                prev_index, prev_line = table_lines[i]
                if prev_line.count('|') >= 7:
                    # 截断到上一条完整用例的位置
                    fixed_content = '\n'.join(lines[:prev_index + 1])
                    logger.info(f"已删除不完整的最后一条用例，保留了{prev_index + 1}行")
                    return fixed_content

            # 如果找不到完整的上一条，直接删除最后5行
            fixed_content = '\n'.join(lines[:-5])
            logger.info(f"删除最后5行不完整的内容")
            return fixed_content

        return test_cases_content

    @staticmethod
    def renumber_test_cases(test_cases_content: str) -> str:
        """
        重新编号测试用例，使其编号连续

        Args:
            test_cases_content: 测试用例内容（字符串）

        Returns:
            str: 重新编号后的测试用例内容
        """
        if not test_cases_content:
            return test_cases_content

        import re

        lines = test_cases_content.split('\n')

        # 找到表格分隔线
        separator_line = None
        separator_index = -1
        for i, line in enumerate(lines):
            if line.strip().startswith('|') and '|' in line and '---' in line:
                separator_line = line
                separator_index = i
                break

        if not separator_line:
            logger.warning("未找到表格分隔线，无法重新编号")
            return test_cases_content

        # 计算列数
        column_count = separator_line.count('|')

        # 找到第一个数据行（包含编号的行）
        first_data_index = -1
        for i in range(separator_index + 1, len(lines)):
            line = lines[i]
            if line.strip().startswith('|') and line.count('|') == column_count:
                first_data_index = i
                break

        if first_data_index == -1:
            logger.warning("未找到任何数据行")
            return test_cases_content

        # 从第一个数据行中提取编号格式
        first_line = lines[first_data_index]
        parts = first_line.split('|')
        if len(parts) < 2:
            logger.warning("无法解析第一列")
            return test_cases_content

        # 获取第一列的编号（例如：IMMSG001）
        first_id = parts[1].strip()

        # 提取编号格式前缀（例如：IMMSG）
        id_match = re.match(r'^([A-Z]+)(\d+)$', first_id)
        if not id_match:
            logger.warning(f"无法识别编号格式: {first_id}")
            return test_cases_content

        prefix = id_match.group(1)  # 例如：IMMSG
        total_cases = 0

        # 重新编号所有数据行
        result_lines = lines[:first_data_index]
        i = first_data_index

        while i < len(lines):
            line = lines[i]

            # 检查是否是数据行
            if not line.strip().startswith('|'):
                # 不是表格行，添加并继续
                result_lines.append(line)
                i += 1
                continue

            # 检查列数是否正确
            if line.count('|') != column_count:
                # 列数不对，可能是空行或其他内容
                result_lines.append(line)
                i += 1
                continue

            # 这是一个数据行，重新编号
            total_cases += 1
            new_id = f"{prefix}{total_cases:03d}"  # 格式：IMMSG001

            # 替换第一列的编号，保持原有格式
            parts = line.split('|')
            if len(parts) >= 2:
                # 保持第一列（空）和第二列（编号）之间的空格
                # 只替换编号部分
                parts[1] = f" {new_id} "
                new_line = '|'.join(parts)
                result_lines.append(new_line)

            i += 1

        renumbered_content = '\n'.join(result_lines)
        logger.info(f"重新编号完成: 共{total_cases}条测试用例，编号范围: {prefix}001-{prefix}{total_cases:03d}")

        return renumbered_content
