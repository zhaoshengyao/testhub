# -*- coding: utf-8 -*-
from django.db import models as django_models
from rest_framework import serializers

from .models import (
    ENGINE_API_SECURITY,
    ApiSecurityRule,
    Finding,
    FindingIgnore,
    ScanRun,
    ScanTask,
)


class ScanTaskSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source='project.name', read_only=True)
    environment_name = serializers.CharField(source='environment.name', read_only=True, default='')
    target_type_display = serializers.CharField(source='get_target_type_display', read_only=True)
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ScanTask
        fields = [
            'id', 'project', 'project_name', 'name', 'description',
            'target_type', 'target_type_display', 'engines', 'scan_path',
            'environment', 'environment_name', 'config',
            'created_by', 'created_by_name', 'created_at', 'updated_at',
        ]
        read_only_fields = ['created_by', 'created_at', 'updated_at']

    def get_created_by_name(self, obj):
        return obj.created_by.username if obj.created_by else None

    def validate_engines(self, value):
        from .adapters import ADAPTERS
        # ``api_security`` 不是子进程引擎（没有 adapter，见 services.run_scan 的 api 分派），
        # 但它是合法的引擎标识 —— 放行以免前端在 api 模式下传它时拿到"未知引擎"这种
        # 费解的报错。真正该不该用它由下面的 validate() 按目标类型判定。
        known = set(ADAPTERS) | {ENGINE_API_SECURITY}
        unknown = [e for e in (value or []) if e not in known]
        if unknown:
            raise serializers.ValidationError(f'未知引擎: {", ".join(unknown)}')
        return value or []

    def validate(self, attrs):
        """引擎必须与目标类型自洽。

        子进程引擎配在 ``api`` 目标上不会报错，只会被 ``run_scan`` 静默跳过
        （``skipped:目标类型不匹配(api)``）—— 用户会以为"扫过了、没漏洞"。
        宁可在保存时就说清楚。
        """
        target_type = attrs.get('target_type')
        if target_type is None:
            target_type = self.instance.target_type if self.instance else ScanTask.TARGET_CODE
        engines = attrs.get('engines')
        if engines is None:
            engines = self.instance.engines if self.instance else []
        if target_type == ScanTask.TARGET_API:
            invalid = [e for e in (engines or []) if e != ENGINE_API_SECURITY]
            if invalid:
                raise serializers.ValidationError({
                    'engines': f'接口目标仅支持 {ENGINE_API_SECURITY} 引擎，不支持：{", ".join(invalid)}',
                })
        elif any(e == ENGINE_API_SECURITY for e in (engines or [])):
            raise serializers.ValidationError({
                'engines': f'{ENGINE_API_SECURITY} 仅用于接口目标（target_type=api）',
            })
        return attrs

    def validate_scan_path(self, value):
        """扫描路径必须落在项目目录内（防任意目录读取）。"""
        from .adapters import resolve_scan_dir
        try:
            resolve_scan_dir(value or '')
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))
        return value

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        return super().create(validated_data)


class ScanRunSerializer(serializers.ModelSerializer):
    task_name = serializers.CharField(read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    trigger_type_display = serializers.CharField(source='get_trigger_type_display', read_only=True)
    duration = serializers.FloatField(read_only=True)
    total_findings = serializers.IntegerField(read_only=True)
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ScanRun
        fields = [
            'id', 'task', 'task_name', 'project', 'project_name',
            'config_snapshot', 'status', 'status_display',
            'trigger_type', 'trigger_type_display',
            'started_at', 'finished_at', 'duration', 'last_heartbeat',
            'counts', 'engine_status', 'engine_files',
            'error_message', 'artifacts',
            'created_by', 'created_by_name', 'created_at', 'updated_at',
            'total_findings',
        ]
        read_only_fields = [
            'status', 'trigger_type', 'started_at', 'finished_at', 'last_heartbeat',
            'counts', 'engine_status', 'engine_files', 'error_message', 'artifacts',
            'created_by', 'created_at', 'updated_at',
        ]

    def get_created_by_name(self, obj):
        return obj.created_by.username if obj.created_by else None


class FindingListSerializer(serializers.ModelSerializer):
    """列表序列化器 —— **不含 raw**（方案 §6.1.1：raw 含源码片段，减少泄漏面与传输量）。

    ``seen_count`` / ``group_first_seen_at`` 是**跨次聚合**信息（C 方案 §5.3 / C4）：
    同一问题被观测到几次、组内最早一次发现时间。
    列表直接读查询层注解（零额外查询）；详情没有注解，退回一次组内聚合查询，
    保证两个接口的口径一致（否则详情会显示"出现 1 次"这种假信息）。
    """

    severity_display = serializers.CharField(source='get_severity_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    engine_display = serializers.CharField(source='get_engine_display', read_only=True)
    #: 该问题在库中被观测到的次数（>1 = 反复出现，说明一直没修掉）
    seen_count = serializers.SerializerMethodField()
    #: 组内**最早**一次发现时间。行级 ``first_seen_at`` 是 ``auto_now_add``，
    #: 对代表行而言它就是"最近一次观测时间"，直接当"首次发现"展示会误导。
    group_first_seen_at = serializers.SerializerMethodField()

    class Meta:
        model = Finding
        fields = [
            'id', 'run', 'project', 'engine', 'engine_display', 'rule_id',
            'severity', 'severity_display', 'raw_severity',
            'title', 'description', 'target', 'location', 'cwe', 'cve',
            'fingerprint', 'status', 'status_display', 'first_seen_at', 'updated_at',
            'seen_count', 'group_first_seen_at',
        ]
        read_only_fields = ['first_seen_at', 'updated_at', 'seen_count', 'group_first_seen_at']

    def _group_stats(self, obj):
        """该 fingerprint 的 (出现次数, 最早发现时间)，结果缓存在实例上避免重复查询。"""
        cached = getattr(obj, '_sec_group_stats', None)
        if cached is None:
            agg = Finding.objects.filter(
                project_id=obj.project_id, fingerprint=obj.fingerprint,
            ).order_by().aggregate(
                n=django_models.Count('id'), first=django_models.Min('first_seen_at'),
            )
            cached = (agg['n'] or 1, agg['first'] or obj.first_seen_at)
            try:
                obj._sec_group_stats = cached
            except AttributeError:  # 极少见的只读实例，退化为不缓存
                pass
        return cached

    def get_seen_count(self, obj):
        annotated = getattr(obj, 'seen_count', None)
        return annotated if annotated is not None else self._group_stats(obj)[0]

    def get_group_first_seen_at(self, obj):
        annotated = getattr(obj, 'group_first_seen_at', None)
        return annotated if annotated is not None else self._group_stats(obj)[1]


class FindingDetailSerializer(FindingListSerializer):
    """详情序列化器 —— 含 raw（仅详情接口返回）。"""

    class Meta(FindingListSerializer.Meta):
        fields = FindingListSerializer.Meta.fields + ['raw']


class FindingStatusUpdateSerializer(serializers.ModelSerializer):
    """漏洞状态变更专用 —— PATCH 只允许改 status。

    列表/详情序列化器把所有字段都暴露为可写，若直接用于 PATCH，调用方就能
    篡改 project / run / fingerprint / title 等（指纹是加白与去重的键，绝不能被改写）。
    """

    class Meta:
        model = Finding
        fields = ['status']


class FindingIgnoreSerializer(serializers.ModelSerializer):
    reason_display = serializers.CharField(source='get_reason_display', read_only=True)
    created_by_name = serializers.SerializerMethodField()
    #: 已过期（不再压制漏洞，但记录保留便于审计）
    expired = serializers.BooleanField(read_only=True)
    #: 当前是否仍在生效
    effective = serializers.BooleanField(read_only=True)

    class Meta:
        model = FindingIgnore
        fields = [
            'id', 'project', 'fingerprint', 'reason', 'reason_display',
            'note', 'expires_at', 'expired', 'effective',
            'created_by', 'created_by_name', 'created_at',
        ]
        read_only_fields = ['created_by', 'created_at']

    def get_created_by_name(self, obj):
        return obj.created_by.username if obj.created_by else None

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        return super().create(validated_data)


class ApiSecurityRuleSerializer(serializers.ModelSerializer):
    category_display = serializers.CharField(source='get_category_display', read_only=True)
    risk_level_display = serializers.CharField(source='get_risk_level_display', read_only=True)
    severity_display = serializers.CharField(source='get_severity_display', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True, default='')

    class Meta:
        model = ApiSecurityRule
        fields = [
            'id', 'category', 'category_display', 'name', 'description',
            'payload_template', 'matcher', 'risk_level', 'risk_level_display',
            'severity', 'severity_display',
            'is_builtin', 'is_active', 'project', 'project_name', 'created_at',
        ]
        read_only_fields = ['is_builtin', 'created_at']

    def validate(self, attrs):
        """matcher 必须有 type 与 expr，否则判定无从下手（早失败好过扫描时炸）。"""
        matcher = attrs.get('matcher') or {}
        if matcher:
            if not matcher.get('type'):
                raise serializers.ValidationError({'matcher': '缺少 type'})
            if not matcher.get('expr') and matcher.get('type') != 'status':
                raise serializers.ValidationError({'matcher': '缺少 expr'})
        return attrs
