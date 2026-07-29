from django.db import models
from django.utils import timezone
from apps.users.models import User
from apps.core.crypto_fields import EncryptedCharField


class AIProviderConfig(models.Model):
    """AI Provider 配置 - 支持 Dify/OpenAI/Anthropic/DeepSeek/Ollama/Groq/Google"""
    PROVIDER_CHOICES = [
        ('dify', 'Dify'),
        ('openai', 'OpenAI'),
        ('anthropic', 'Anthropic'),
        ('deepseek', 'DeepSeek'),
        ('ollama', 'Ollama (本地)'),
        ('groq', 'Groq'),
        ('google', 'Google GenAI'),
    ]

    provider_type = models.CharField(max_length=20, choices=PROVIDER_CHOICES, default='dify', verbose_name='Provider类型')
    name = models.CharField(max_length=100, verbose_name='配置名称', help_text='给配置起个名字便于识别')
    api_url = models.URLField(max_length=500, blank=True, default='', verbose_name='API URL', help_text='API endpoint URL（部分 Provider 有默认值）')
    api_key = EncryptedCharField(max_length=500, blank=True, default='', verbose_name='API Key', help_text='API 密钥（Ollama 可留空，落库加密存储）')
    model_name = models.CharField(max_length=100, blank=True, default='', verbose_name='模型名称', help_text='如 gpt-4o-mini, claude-3-5-sonnet 等（Dify 不需要）')
    extra_config = models.JSONField(default=dict, blank=True, verbose_name='额外配置', help_text='temperature, max_tokens 等参数')
    is_active = models.BooleanField(default=False, verbose_name='是否启用')
    created_at = models.DateTimeField(default=timezone.now, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'ai_provider_configs'
        verbose_name = 'AI Provider配置'
        verbose_name_plural = 'AI Provider配置'
        ordering = ['-created_at']

    def __str__(self):
        provider_display = dict(self.PROVIDER_CHOICES).get(self.provider_type, self.provider_type)
        status = 'Active' if self.is_active else 'Inactive'
        return f"{self.name} ({provider_display}) - {status}"

    @classmethod
    def get_active_config(cls):
        """获取当前激活的配置"""
        return cls.objects.filter(is_active=True).first()


class AssistantSession(models.Model):
    """智能助手会话记录"""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='assistant_sessions', verbose_name='用户')
    session_id = models.CharField(max_length=200, verbose_name='会话ID')
    conversation_id = models.CharField(max_length=200, blank=True, null=True, verbose_name='对话ID')
    title = models.CharField(max_length=500, blank=True, verbose_name='会话标题')
    provider_name = models.CharField(max_length=50, blank=True, default='', verbose_name='AI Provider')
    model_name = models.CharField(max_length=100, blank=True, default='', verbose_name='模型名称')
    created_at = models.DateTimeField(default=timezone.now, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'assistant_sessions'
        verbose_name = '智能助手会话'
        verbose_name_plural = '智能助手会话'
        ordering = ['-updated_at']

    def __str__(self):
        return f"{self.user.username} - {self.title or self.session_id}"


class ChatMessage(models.Model):
    """聊天消息记录"""
    ROLE_CHOICES = [
        ('user', '用户'),
        ('assistant', '助手'),
        ('system', '系统'),
    ]

    session = models.ForeignKey(AssistantSession, on_delete=models.CASCADE, related_name='chat_messages', verbose_name='会话')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, verbose_name='角色')
    content = models.TextField(verbose_name='消息内容')
    conversation_id = models.CharField(max_length=200, blank=True, null=True, verbose_name='对话ID')
    message_id = models.CharField(max_length=200, blank=True, null=True, verbose_name='消息ID')
    provider_name = models.CharField(max_length=50, blank=True, default='', verbose_name='AI Provider')
    model_name = models.CharField(max_length=100, blank=True, default='', verbose_name='模型名称')
    token_usage = models.JSONField(default=dict, blank=True, verbose_name='Token用量')
    created_at = models.DateTimeField(default=timezone.now, verbose_name='创建时间')

    class Meta:
        db_table = 'chat_messages'
        verbose_name = '聊天消息'
        verbose_name_plural = '聊天消息'
        ordering = ['created_at']

    def __str__(self):
        return f"{self.get_role_display()}: {self.content[:50]}"
