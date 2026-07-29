from django.contrib import admin
from .models import MockProject, MockRoute, MockLog


@admin.register(MockProject)
class MockProjectAdmin(admin.ModelAdmin):
    list_display = ['name', 'project_key', 'status', 'owner', 'cors_enabled', 'created_at', 'updated_at']
    list_filter = ['status', 'created_at']
    search_fields = ['name', 'description', 'project_key']
    filter_horizontal = ['members']


@admin.register(MockRoute)
class MockRouteAdmin(admin.ModelAdmin):
    list_display = ['name', 'project', 'method', 'path', 'status_code', 'content_type', 'is_active', 'priority', 'created_at']
    list_filter = ['method', 'is_active', 'content_type', 'created_at']
    search_fields = ['name', 'path', 'description']
    raw_id_fields = ['project']


@admin.register(MockLog)
class MockLogAdmin(admin.ModelAdmin):
    list_display = ['project', 'request_method', 'request_path', 'response_status', 'matched', 'ip_address', 'created_at']
    list_filter = ['matched', 'request_method', 'response_status', 'created_at']
    search_fields = ['request_path']
    raw_id_fields = ['project', 'route']
