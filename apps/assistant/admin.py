from django.contrib import admin
from .models import AIProviderConfig, AssistantSession, ChatMessage


@admin.register(AIProviderConfig)
class AIProviderConfigAdmin(admin.ModelAdmin):
    list_display = ['name', 'provider_type', 'model_name', 'is_active', 'created_at', 'updated_at']
    list_filter = ['provider_type', 'is_active', 'created_at']
    search_fields = ['name', 'api_url']
    readonly_fields = ['created_at', 'updated_at']


@admin.register(AssistantSession)
class AssistantSessionAdmin(admin.ModelAdmin):
    list_display = ['user', 'title', 'session_id', 'provider_name', 'model_name', 'created_at', 'updated_at']
    list_filter = ['provider_name', 'created_at', 'updated_at']
    search_fields = ['user__username', 'title', 'session_id']
    readonly_fields = ['created_at', 'updated_at']


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ['session', 'role', 'provider_name', 'model_name', 'content_preview', 'created_at']
    list_filter = ['role', 'provider_name', 'created_at']
    search_fields = ['session__title', 'content']
    readonly_fields = ['created_at']

    def content_preview(self, obj):
        return obj.content[:100] + '...' if len(obj.content) > 100 else obj.content
    content_preview.short_description = '消息内容预览'
