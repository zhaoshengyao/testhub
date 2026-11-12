# -*- coding: utf-8 -*-
from django.utils import timezone
from rest_framework import serializers

from .api_snapshot import store_form_config
from .models import PerfBaseline, PerfScenario, PerfScheduledTask, PerfTestRun, PerfMetricSample


class PerfScenarioSerializer(serializers.ModelSerializer):
    created_by_name = serializers.SerializerMethodField()
    mode_display = serializers.CharField(source='get_mode_display', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)

    class Meta:
        model = PerfScenario
        fields = [
            'id', 'project', 'project_name', 'name', 'description',
            'mode', 'mode_display', 'locustfile', 'form_config',
            'default_users', 'default_spawn_rate', 'default_run_time',
            'created_by', 'created_by_name', 'created_at', 'updated_at',
        ]
        read_only_fields = ['created_by', 'created_at', 'updated_at']

    def get_created_by_name(self, obj):
        return obj.created_by.username if obj.created_by else None

    def validate(self, attrs):
        """表单模式：**只接受** ``tasks=[{request_id, weight}]``，且**只落引用**。

        两件事在这里同时发生：

        1. **忽略客户端的一切定义字段** —— 传上来的 method / path / headers / body
           一律不读，服务端按 ``request_id`` 认接口。伪造请求参数不会生效。
        2. **只持久化引用** —— ``form_config`` 里存的是 ``[{request_id, weight}]``
           （见 ``api_snapshot.store_form_config``），请求内容留到**执行时**现读，
           所以压测永远跟着接口走；保存阶段仍跑一遍能力边界校验，让用户当场看到
           "这个接口压不了"，而不是等点执行才报错。
        """
        mode = attrs.get('mode', getattr(self.instance, 'mode', PerfScenario.MODE_FORM))
        if mode != PerfScenario.MODE_FORM:
            return attrs

        project = attrs.get('project') or getattr(self.instance, 'project', None)
        if project is None:
            raise serializers.ValidationError({'project': '请选择所属项目'})

        form_config = attrs.get('form_config')
        if form_config is None:
            form_config = getattr(self.instance, 'form_config', None)
        if not isinstance(form_config, dict):
            raise serializers.ValidationError({'form_config': '表单配置格式不正确'})

        try:
            attrs['form_config'] = store_form_config(project.id, form_config.get('tasks'))
        except ValueError as exc:
            raise serializers.ValidationError({'form_config': str(exc)})
        return attrs

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        return super().create(validated_data)


class PerfScheduledTaskSerializer(serializers.ModelSerializer):
    """压测定时任务（P4-a）。

    ⚠️ ``next_run_time`` 的初始化是**易漏且致命**的一环：``should_run_now()`` 在它为
    ``None`` 时恒为 False —— 只把任务建成 ``ACTIVE`` 而不写它，任务会永远不被调度、
    且不报任何错。故 ``create`` / ``update`` 都在这里补上（``activate`` 在视图里）。
    """

    scenario_name = serializers.CharField(source='scenario.name', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)
    environment_name = serializers.CharField(source='environment.name', read_only=True, default='')
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    trigger_type_display = serializers.CharField(source='get_trigger_type_display', read_only=True)
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = PerfScheduledTask
        fields = [
            'id', 'project', 'project_name', 'name', 'description',
            'scenario', 'scenario_name', 'environment', 'environment_name',
            'users', 'spawn_rate', 'run_time',
            'trigger_type', 'trigger_type_display',
            'cron_expression', 'interval_seconds', 'execute_at',
            'status', 'status_display',
            'last_run_time', 'next_run_time',
            'total_runs', 'successful_runs', 'failed_runs', 'skipped_runs',
            'last_result', 'error_message',
            'created_by', 'created_by_name', 'created_at', 'updated_at',
        ]
        read_only_fields = [
            'last_run_time', 'next_run_time',
            'total_runs', 'successful_runs', 'failed_runs', 'skipped_runs',
            'last_result', 'error_message',
            'created_by', 'created_at', 'updated_at',
        ]

    def get_created_by_name(self, obj):
        return obj.created_by.username if obj.created_by else None

    def validate(self, attrs):
        scenario = attrs.get('scenario') or getattr(self.instance, 'scenario', None)
        project = attrs.get('project') or getattr(self.instance, 'project', None)

        # 冗余字段 project 与 scenario.project 的一致性 —— 写歪了过滤/权限全错
        if scenario is None:
            raise serializers.ValidationError({'scenario': '请选择要执行的压测场景'})
        if project is None:
            raise serializers.ValidationError({'project': '请选择所属项目'})
        if scenario.project_id != project.id:
            raise serializers.ValidationError({'scenario': '所选场景不属于该项目'})

        # 表单模式必须有环境（host 来自环境；脚本模式不强制）
        environment = attrs.get('environment', getattr(self.instance, 'environment', None))
        if scenario.mode == PerfScenario.MODE_FORM and environment is None:
            raise serializers.ValidationError(
                {'environment': '表单模式场景必须选择目标环境 —— 压测路径取自接口的相对路径，'
                                'host 由环境决定'}
            )

        trigger_type = attrs.get('trigger_type') or getattr(
            self.instance, 'trigger_type', PerfScheduledTask.TRIGGER_CRON)

        if trigger_type == PerfScheduledTask.TRIGGER_CRON:
            expr = attrs.get('cron_expression', getattr(self.instance, 'cron_expression', ''))
            if not expr:
                raise serializers.ValidationError({'cron_expression': 'Cron 表达式不能为空'})
        elif trigger_type == PerfScheduledTask.TRIGGER_INTERVAL:
            seconds = attrs.get('interval_seconds', getattr(self.instance, 'interval_seconds', None))
            if not seconds or int(seconds) <= 0:
                raise serializers.ValidationError({'interval_seconds': '间隔秒数必须大于 0'})
        elif trigger_type == PerfScheduledTask.TRIGGER_ONCE:
            execute_at = attrs.get('execute_at', getattr(self.instance, 'execute_at', None))
            if not execute_at:
                raise serializers.ValidationError({'execute_at': '执行时间不能为空'})
            # 只在"本次提交了时间 / 本次切换成 ONCE"时校验时间必须晚于现在：
            # 否则给一条已跑完的单次任务改名会被误拒（它的 execute_at 天然是过去）
            if ('execute_at' in attrs or attrs.get('trigger_type') == PerfScheduledTask.TRIGGER_ONCE) \
                    and execute_at <= timezone.now():
                raise serializers.ValidationError(
                    {'execute_at': '执行时间必须晚于当前时间 —— 否则任务建了却永不触发'}
                )

        return attrs

    def create(self, validated_data):
        """建任务并**立即写入 ``next_run_time``**（先算再存，避免建出永不触发的孤儿）。"""
        validated_data['created_by'] = self.context['request'].user
        task = PerfScheduledTask(**validated_data)
        next_run = task.calculate_next_run()
        if next_run is None:
            raise serializers.ValidationError({
                'trigger_type': '触发规则解析不出下次执行时间，任务建了也不会触发'
                                '（Cron 表达式无效 / 间隔为空 / 单次执行时间已过）',
            })
        task.next_run_time = next_run
        task.save()
        return task

    def update(self, instance, validated_data):
        """改了触发规则/时间 → 重算；暂停态 → 置空（暂停即无下次）。"""
        task = super().update(instance, validated_data)
        if task.status == PerfScheduledTask.STATUS_PAUSED:
            task.next_run_time = None
        else:
            task.next_run_time = task.calculate_next_run()
        task.save(update_fields=['next_run_time', 'updated_at'])
        return task


class PerfBaselineSerializer(serializers.ModelSerializer):
    """性能基线（P4-b）。

    三条校验**必须在服务端**（照本项目"服务端权威"的一贯做法）：前端"从该场景的成功
    执行里挑"只是交互便利，接口收到什么都要自证合法 —— 否则基线本身就是坏的
    （比到别的场景、比一次失败、或对着空汇总比）。
    """

    scenario_name = serializers.CharField(source='scenario.name', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)
    created_by_name = serializers.SerializerMethodField()
    baseline_run_summary = serializers.SerializerMethodField()

    class Meta:
        model = PerfBaseline
        fields = [
            'id', 'project', 'project_name', 'scenario', 'scenario_name',
            'name', 'baseline_run', 'baseline_run_summary',
            'threshold_rules', 'note',
            'created_by', 'created_by_name', 'created_at',
        ]
        read_only_fields = ['created_by', 'created_at']

    def get_created_by_name(self, obj):
        return obj.created_by.username if obj.created_by else None

    def get_baseline_run_summary(self, obj):
        """基准执行的核心指标（列表页直接展示"跟什么比"，不必再拉一次 run）。"""
        run = obj.baseline_run
        if run is None:
            return None
        summary = run.stats_summary or {}
        return {
            'id': run.id,
            'finished_at': run.finished_at,
            'environment_name': run.environment.name if run.environment_id else '',
            'users': (run.config or {}).get('users'),
            'p95': summary.get('p95'),
            'p99': summary.get('p99'),
            'rps': summary.get('rps'),
            'fail_ratio': summary.get('fail_ratio'),
        }

    def validate(self, attrs):
        scenario = attrs.get('scenario') or getattr(self.instance, 'scenario', None)
        project = attrs.get('project') or getattr(self.instance, 'project', None)
        if scenario is None:
            raise serializers.ValidationError({'scenario': '请选择基线所属场景'})
        if project is None:
            raise serializers.ValidationError({'project': '请选择所属项目'})
        if scenario.project_id != project.id:
            raise serializers.ValidationError({'scenario': '所选场景不属于该项目'})

        baseline_run = attrs.get('baseline_run', getattr(self.instance, 'baseline_run', None))
        if baseline_run is None:
            raise serializers.ValidationError({'baseline_run': '请选择一次执行作为基准'})
        if baseline_run.scenario_id != scenario.id:
            raise serializers.ValidationError(
                {'baseline_run': '基准执行必须属于同一场景 —— 不同场景的压测参数不同，不可比'}
            )
        if baseline_run.status != PerfTestRun.STATUS_SUCCESS:
            raise serializers.ValidationError(
                {'baseline_run': '基准执行必须是**成功**的压测（失败的执行没有参考价值）'}
            )

        summary = baseline_run.stats_summary or {}
        core_keys = ('p95', 'p99', 'avg_ms', 'rps', 'fail_ratio', 'total_requests')
        if not summary or not any(k in summary for k in core_keys):
            raise serializers.ValidationError(
                {'baseline_run': '基准执行没有可用的统计汇总，无法作为基线（请选一次数据完整的执行）'}
            )
        return attrs

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        return super().create(validated_data)


class PerfMetricSampleSerializer(serializers.ModelSerializer):
    class Meta:
        model = PerfMetricSample
        fields = [
            'id', 'run', 'ts', 'elapsed', 'user_count', 'rps', 'fail_rps',
            'avg_ms', 'p50', 'p95', 'p99', 'max_ms',
            'total_requests', 'total_failures', 'fail_ratio',
        ]


class PerfTestRunSerializer(serializers.ModelSerializer):
    scenario_name = serializers.CharField(read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)
    environment_name = serializers.CharField(source='environment.name', read_only=True, default='')
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    trigger_type_display = serializers.CharField(source='get_trigger_type_display', read_only=True)
    duration = serializers.FloatField(read_only=True)
    created_by_name = serializers.SerializerMethodField()
    report_url = serializers.SerializerMethodField()

    class Meta:
        model = PerfTestRun
        fields = [
            'id', 'scenario', 'scenario_name', 'project', 'project_name',
            'environment', 'environment_name', 'config',
            'status', 'status_display', 'trigger_type', 'trigger_type_display',
            'started_at', 'finished_at', 'duration', 'last_heartbeat',
            'stats_summary', 'artifacts', 'error_message',
            'created_by', 'created_by_name', 'created_at', 'updated_at',
            'report_url',
        ]
        read_only_fields = [
            'status', 'trigger_type', 'started_at', 'finished_at', 'last_heartbeat',
            'stats_summary', 'artifacts', 'error_message',
            'created_by', 'created_at', 'updated_at',
        ]

    def get_created_by_name(self, obj):
        return obj.created_by.username if obj.created_by else None

    def get_report_url(self, obj):
        """报告仅经签名端点下载（scope='perf' 隔离，防跨模块 token 复用）。"""
        if not obj.artifacts or not obj.artifacts.get('html_report'):
            return None
        from apps.core.security import sign_report_token
        token = sign_report_token(obj.id, scope='perf')
        return f'/api/perf-testing/runs/{obj.id}/report/?token={token}'
