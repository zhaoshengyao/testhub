"""AI 测试流水线 - 序列化器"""

import uuid
from django.db.models import Q
from rest_framework import serializers
from .models import PipelineRun
from apps.users.serializers import UserSerializer
from apps.projects.models import Project
from apps.api_testing.models import ApiProject


class PipelineRunSerializer(serializers.ModelSerializer):
    """流水线运行详情序列化器"""
    created_by = UserSerializer(read_only=True)
    project_name = serializers.SerializerMethodField()

    class Meta:
        model = PipelineRun
        fields = [
            'id', 'name', 'project', 'project_name', 'created_by',
            'source', 'input_config', 'status', 'current_stage',
            'progress', 'artifacts', 'error_message', 'options',
            'created_at', 'started_at', 'completed_at',
        ]
        read_only_fields = [
            'id', 'status', 'current_stage', 'progress', 'artifacts',
            'error_message', 'created_at', 'started_at', 'completed_at',
        ]

    def get_project_name(self, obj):
        return obj.project.name if obj.project else ''

    def to_representation(self, instance):
        """序列化输出时剥离加密凭据（credentials_enc），避免密文泄露到接口响应。"""
        data = super().to_representation(instance)
        api_scan = (data.get('input_config') or {}).get('api_scan') or {}
        if isinstance(api_scan, dict) and 'credentials_enc' in api_scan:
            safe_scan = dict(api_scan)
            safe_scan.pop('credentials_enc', None)
            data['input_config'] = {**data.get('input_config', {}), 'api_scan': safe_scan}
        return data


class PipelineRunCreateSerializer(serializers.Serializer):
    """流水线创建序列化器"""
    name = serializers.CharField(max_length=200, help_text='流水线名称')
    project_id = serializers.IntegerField(help_text='项目ID')
    source = serializers.ChoiceField(
        choices=['text', 'ai_recognition'],
        default='text',
        help_text='需求来源：text(文本需求) / ai_recognition(原型识别)',
    )
    requirement_text = serializers.CharField(
        required=False, allow_blank=True,
        help_text='需求文本（source=text 时必填）',
    )
    target_url = serializers.CharField(
        required=False, allow_blank=True,
        help_text='原型/项目 URL（source=ai_recognition 时必填）',
    )
    ai_instruction = serializers.CharField(
        required=False, allow_blank=True, default='',
        help_text='AI 指令（可选）',
    )
    auto_review = serializers.BooleanField(
        default=True,
        help_text='是否自动评审通过',
    )
    api_scan = serializers.JSONField(
        required=False,
        default=dict,
        help_text='接口扫描配置（enabled/api_project_id/explore_mode/reuse_storage_state/'
                  'manual→instruction | ai_explore→goal/max_steps/max_depth/max_requests/'
                  'domains/account/password）。reuse_storage_state=true 时复用上一次运行的登录态免密重跑；'
                  '凭据仅运行时使用，不持久化',
    )

    def validate_project_id(self, value):
        # 校验项目存在且当前用户为 owner 或成员（P2-3：补归属校验，避免对任意项目发起流水线）
        user = self.context['request'].user
        visible = Project.objects.filter(
            Q(id=value),
            Q(owner=user) | Q(members=user),
        ).exists()
        if not visible:
            raise serializers.ValidationError(f'项目 ID={value} 不存在或当前用户无权访问')
        return value

    def validate(self, data):
        source = data.get('source', 'text')
        if source == 'text' and not data.get('requirement_text'):
            raise serializers.ValidationError('文本需求模式下 requirement_text 不能为空')
        if source == 'ai_recognition' and not data.get('target_url'):
            raise serializers.ValidationError('原型识别模式下 target_url 不能为空')

        # 接口扫描配置校验（P2-5：存在性 + 可见性）
        api_scan = data.get('api_scan') or {}
        if api_scan.get('enabled'):
            api_project_id = api_scan.get('api_project_id')
            if not api_project_id:
                raise serializers.ValidationError('接口扫描已启用时 api_project_id 不能为空')
            user = self.context['request'].user
            visible = ApiProject.objects.filter(
                Q(id=api_project_id),
                Q(owner=user) | Q(members=user),
            ).exists()
            if not visible:
                raise serializers.ValidationError(
                    f'api_project_id={api_project_id} 不存在或当前用户无权访问'
                )
            # 采集策略：swagger（规范抓取）/ manual / ai_explore（浏览器全量扫描）。
            # strategy 优先，缺省回退到 explore_mode（向后兼容）。
            strategy = (
                api_scan.get('strategy')
                or (api_scan.get('explore_mode') or 'manual')
            ).lower()
            if strategy not in ('manual', 'ai_explore', 'swagger'):
                raise serializers.ValidationError(
                    f'接口扫描策略 strategy={strategy} 非法，仅支持 manual / ai_explore / swagger'
                )
            if strategy == 'swagger':
                # swagger 策略：必须有 swagger_url，且为基础 http(s) 地址
                # （完整 SSRF 协议校验在 worker 内执行）
                swagger_url = api_scan.get('swagger_url')
                if not swagger_url:
                    raise serializers.ValidationError('swagger 策略下 swagger_url 不能为空')
                if not isinstance(swagger_url, str) or not swagger_url.lower().startswith(('http://', 'https://')):
                    raise serializers.ValidationError('swagger_url 必须是 http(s) 开头的 URL')
                # swagger 抓取无需登录凭据
            else:
                explore_mode = (api_scan.get('explore_mode') or 'manual').lower()
                if explore_mode not in ('manual', 'ai_explore'):
                    raise serializers.ValidationError(
                        f'explore_mode={explore_mode} 非法，仅支持 manual / ai_explore'
                    )
            reuse = api_scan.get('reuse_storage_state')
            if reuse is not None and not isinstance(reuse, bool):
                raise serializers.ValidationError('reuse_storage_state 必须为布尔值')

            # domains 必须为字符串数组（避免误传字符串被逐字符拆成破碎 allowlist）
            domains = api_scan.get('domains')
            if domains is not None:
                if not isinstance(domains, list):
                    raise serializers.ValidationError('domains 必须为字符串数组')
                if not all(isinstance(d, str) for d in domains):
                    raise serializers.ValidationError('domains 元素必须为字符串')
        return data

    def create(self, validated_data):
        # 单次查询 project，避免视图层重复查库（P3-2）
        project = Project.objects.get(id=validated_data['project_id'])

        # 接口扫描：account/password 加密为 credentials_enc 后落库（§六 不落明文），
        # 凭据经加密通道存储，运行时由 worker 解密使用，绝不进 Celery broker 明文。
        api_scan = validated_data.pop('api_scan', None) or {}
        account = api_scan.get('account', '')
        password = api_scan.get('password', '')
        persisted_scan = {
            k: v for k, v in api_scan.items()
            if k not in ('account', 'password')
        }
        if account or password:
            import json as _json
            from apps.api_testing.crypto import VariableCrypto
            persisted_scan['credentials_enc'] = VariableCrypto().encrypt(
                _json.dumps({'account': account, 'password': password}, ensure_ascii=False)
            )

        return PipelineRun.objects.create(
            name=validated_data['name'],
            project=project,
            created_by=self.context['request'].user,
            source=validated_data['source'],
            input_config={
                'source': validated_data['source'],
                'requirement_text': validated_data.get('requirement_text', ''),
                'target_url': validated_data.get('target_url', ''),
                'ai_instruction': validated_data.get('ai_instruction', ''),
                'api_scan': persisted_scan,
            },
            options={
                'auto_review': validated_data.get('auto_review', True),
            },
            status='created',
            progress=0,
        )


class PipelineRunListSerializer(serializers.ModelSerializer):
    """流水线列表（不含 input_config 大字段）"""
    created_by = UserSerializer(read_only=True)
    project_name = serializers.SerializerMethodField()

    class Meta:
        model = PipelineRun
        fields = [
            'id', 'name', 'project', 'project_name', 'created_by',
            'source', 'status', 'current_stage', 'progress',
            'created_at', 'started_at', 'completed_at',
        ]

    def get_project_name(self, obj):
        return obj.project.name if obj.project else ''
