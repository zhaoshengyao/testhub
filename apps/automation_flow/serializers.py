# -*- coding: utf-8 -*-
from rest_framework import serializers

from .models import AutomationFlowRun


class AutomationFlowRunSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source='project.name', read_only=True)
    creator_name = serializers.CharField(source='creator.username', read_only=True)
    api_environment_name = serializers.CharField(source='api_environment.name', read_only=True)
    report_count = serializers.SerializerMethodField()
    defect_count = serializers.SerializerMethodField()

    class Meta:
        model = AutomationFlowRun
        fields = [
            'id', 'project', 'project_name', 'creator', 'creator_name',
            'status', 'current_stage', 'progress',
            'source_case_ids', 'allocation',
            'ui_base_url', 'api_environment', 'api_environment_name', 'source_run',
            'artifacts', 'stage_logs', 'error_message',
            'last_heartbeat', 'started_at', 'completed_at', 'created_at', 'updated_at',
            'report_count', 'defect_count',
        ]
        read_only_fields = fields

    def get_report_count(self, obj):
        return obj.reports.count()

    def get_defect_count(self, obj):
        return len((obj.artifacts or {}).get('defect_ids') or [])


class AutomationFlowCreateSerializer(serializers.Serializer):
    """create_flow 入参（方案 3.4）。"""

    project_id = serializers.IntegerField()
    case_ids = serializers.ListField(
        child=serializers.IntegerField(), allow_empty=False, min_length=1)
    case_allocations = serializers.ListField(
        child=serializers.DictField(), allow_empty=True, required=False, default=list)
    api_environment_id = serializers.IntegerField(required=False, allow_null=True, default=None)
    source_run_id = serializers.IntegerField(required=False, allow_null=True, default=None)
    # 项目未配置 UI 基础 URL 时的补填值（仅空项目会回写，不覆盖既有配置）
    ui_base_url = serializers.CharField(required=False, allow_blank=True, default='', trim_whitespace=True)
