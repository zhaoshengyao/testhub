# -*- coding: utf-8 -*-
from rest_framework import serializers

from .models import AutomationFlowRun


class AutomationFlowRunSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source='project.name', read_only=True)
    creator_name = serializers.CharField(source='creator.username', read_only=True)
    api_environment_name = serializers.CharField(source='api_environment.name', read_only=True)
    report_count = serializers.SerializerMethodField()
    defect_count = serializers.SerializerMethodField()
    latest_summary = serializers.SerializerMethodField()
    # 同一项目内按创建顺序的轮次号（第 N 轮），由视图 annotate 提供
    round_no = serializers.IntegerField(read_only=True)

    class Meta:
        model = AutomationFlowRun
        fields = [
            'id', 'project', 'project_name', 'creator', 'creator_name',
            'status', 'current_stage', 'progress',
            'source_case_ids', 'allocation',
            'ui_base_url', 'api_environment', 'api_environment_name', 'source_run',
            'artifacts', 'stage_logs', 'error_message',
            'last_heartbeat', 'started_at', 'completed_at', 'created_at', 'updated_at',
            'report_count', 'defect_count', 'latest_summary', 'round_no',
        ]
        read_only_fields = fields

    def get_report_count(self, obj):
        return obj.reports.count()

    def get_defect_count(self, obj):
        return len((obj.artifacts or {}).get('defect_ids') or [])

    def get_latest_summary(self, obj):
        """最新报告（终版 v2 优先）的执行汇总，供列表页直接展示通过率。
        reports 已被视图 prefetch，此处不再产生额外查询。"""
        reps = list(obj.reports.all())
        if not reps:
            return None
        rep = max(reps, key=lambda r: r.version)
        summary = rep.summary or {}
        execs = summary.get('executions') or []
        passed = sum(int(e.get('passed') or 0) for e in execs)
        failed = sum(int(e.get('failed') or 0) for e in execs)
        total = sum(int(e.get('total') or 0) for e in execs)
        flaky = sum(int(e.get('flaky') or 0) for e in execs)
        return {
            'report_version': rep.version,
            'passed': passed,
            'failed': failed,
            'total': total,
            'flaky': flaky,
        }


class AutomationFlowRunListSerializer(AutomationFlowRunSerializer):
    """列表专用瘦身版：剥掉 artifacts/stage_logs（case_map 可达数百 KB，
    11 条 flow 的列表响应曾达 5MB，拖垮前端）。

    列表页只用到 artifacts 里的三个统计值，改为后端预提取的轻量字段：
    ui_generated / needs_manual_binding / case_count。详情接口仍用全量版。
    """
    ui_generated = serializers.SerializerMethodField()
    needs_manual_binding = serializers.SerializerMethodField()
    case_count = serializers.SerializerMethodField()

    class Meta(AutomationFlowRunSerializer.Meta):
        fields = [
            'id', 'project', 'project_name', 'creator', 'creator_name',
            'status', 'current_stage', 'progress',
            'ui_base_url', 'source_run',
            'error_message', 'last_heartbeat', 'started_at', 'completed_at',
            'created_at', 'updated_at',
            'report_count', 'defect_count', 'latest_summary', 'round_no',
            'ui_generated', 'needs_manual_binding', 'case_count',
        ]

    def get_ui_generated(self, obj):
        case_map = (obj.artifacts or {}).get('case_map') or {}
        return sum(1 for v in case_map.values() if v.get('status') == 'generated')

    def get_needs_manual_binding(self, obj):
        v = (obj.artifacts or {}).get('needs_manual_binding') or 0
        return v if isinstance(v, int) else len(v)

    def get_case_count(self, obj):
        return len((obj.artifacts or {}).get('case_map') or {})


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
    # UI 登录凭据（可选）：加密落库 input_config.credentials_enc，供共享登录态使用
    login_username = serializers.CharField(required=False, allow_blank=True, default='', trim_whitespace=False)
    login_password = serializers.CharField(required=False, allow_blank=True, default='', trim_whitespace=False,
                                           write_only=True)
    # 执行配置（可选）：{case_interval_ms: 0..60000, retry_failed_once: bool}
    execution_config = serializers.DictField(required=False, default=dict)
