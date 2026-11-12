# -*- coding: utf-8 -*-
from django.contrib import admin

from .models import ApiSecurityRule, Finding, FindingIgnore, ScanRun, ScanTask


@admin.register(ScanTask)
class ScanTaskAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'project', 'target_type', 'created_by', 'created_at')
    list_filter = ('target_type', 'project')
    search_fields = ('name', 'description')


@admin.register(ScanRun)
class ScanRunAdmin(admin.ModelAdmin):
    list_display = ('id', 'task', 'project', 'status', 'trigger_type', 'started_at', 'finished_at')
    list_filter = ('status', 'trigger_type', 'project')


@admin.register(Finding)
class FindingAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'severity', 'engine', 'rule_id', 'status', 'project', 'first_seen_at')
    list_filter = ('severity', 'engine', 'status', 'project')
    search_fields = ('title', 'rule_id', 'target', 'location', 'cve')
    readonly_fields = ('fingerprint',)


@admin.register(FindingIgnore)
class FindingIgnoreAdmin(admin.ModelAdmin):
    list_display = ('id', 'project', 'fingerprint', 'reason', 'expires_at', 'created_by', 'created_at')
    list_filter = ('reason', 'project')


@admin.register(ApiSecurityRule)
class ApiSecurityRuleAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'category', 'severity', 'risk_level', 'is_active', 'is_builtin', 'project')
    list_filter = ('category', 'severity', 'risk_level', 'is_active', 'is_builtin')
    search_fields = ('name', 'description')