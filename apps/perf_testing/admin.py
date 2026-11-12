# -*- coding: utf-8 -*-
from django.contrib import admin

from .models import PerfBaseline, PerfScenario, PerfScheduledTask, PerfTestRun, PerfMetricSample


@admin.register(PerfScenario)
class PerfScenarioAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'project', 'mode', 'created_by', 'updated_at')
    list_filter = ('mode', 'project')
    search_fields = ('name', 'description')


@admin.register(PerfTestRun)
class PerfTestRunAdmin(admin.ModelAdmin):
    list_display = ('id', 'scenario_name', 'project', 'status', 'trigger_type', 'created_at')
    list_filter = ('status', 'trigger_type', 'project')
    search_fields = ('scenario__name',)


@admin.register(PerfMetricSample)
class PerfMetricSampleAdmin(admin.ModelAdmin):
    list_display = ('id', 'run', 'elapsed', 'user_count', 'rps', 'fail_ratio')
    list_filter = ('run',)


@admin.register(PerfScheduledTask)
class PerfScheduledTaskAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'project', 'scenario', 'trigger_type', 'status',
                    'next_run_time', 'total_runs', 'skipped_runs')
    list_filter = ('status', 'trigger_type', 'project')
    search_fields = ('name', 'description')


@admin.register(PerfBaseline)
class PerfBaselineAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'project', 'scenario', 'baseline_run', 'created_at')
    list_filter = ('project', 'scenario')
    search_fields = ('name', 'note')
