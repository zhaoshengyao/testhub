from django.contrib import admin
from .models import VariableGroup, Variable


@admin.register(VariableGroup)
class VariableGroupAdmin(admin.ModelAdmin):
    list_display = ['name', 'project', 'scope', 'created_by', 'created_at']
    list_filter = ['scope', 'created_at']
    search_fields = ['name', 'description']


@admin.register(Variable)
class VariableAdmin(admin.ModelAdmin):
    list_display = ['key', 'group', 'type', 'is_active', 'created_by', 'created_at']
    list_filter = ['type', 'is_active', 'group__scope']
    search_fields = ['key', 'description']
