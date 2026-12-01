# -*- coding: utf-8 -*-
from django.contrib import admin

from .models import AutomationFlowRun, AutomationReport


@admin.register(AutomationFlowRun)
class AutomationFlowRunAdmin(admin.ModelAdmin):
    list_display = ['id', 'project', 'creator', 'status', 'progress', 'last_heartbeat', 'created_at']
    list_filter = ['status', 'project']
    search_fields = ['id', 'project__name', 'creator__username']
    readonly_fields = [f.name for f in AutomationFlowRun._meta.fields]
    date_hierarchy = 'created_at'


@admin.register(AutomationReport)
class AutomationReportAdmin(admin.ModelAdmin):
    list_display = ['id', 'flow', 'version', 'generated_by', 'updated_at']
    list_filter = ['version']
    raw_id_fields = ['flow', 'generated_by']
    readonly_fields = [f.name for f in AutomationReport._meta.fields]
