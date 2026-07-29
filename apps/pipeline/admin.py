from django.contrib import admin
from .models import PipelineRun


@admin.register(PipelineRun)
class PipelineRunAdmin(admin.ModelAdmin):
    list_display = ['name', 'project', 'source', 'status', 'progress', 'created_by', 'created_at']
    list_filter = ['status', 'source', 'created_at']
    search_fields = ['name', 'error_message']
    readonly_fields = ['id', 'created_at']
    fieldsets = (
        ('基本信息', {
            'fields': ('id', 'name', 'project', 'created_by', 'source', 'input_config')
        }),
        ('状态', {
            'fields': ('status', 'current_stage', 'progress', 'error_message', 'options')
        }),
        ('产物', {
            'fields': ('artifacts',)
        }),
        ('时间', {
            'fields': ('created_at', 'started_at', 'completed_at')
        }),
    )
