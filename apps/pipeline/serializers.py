"""AI 测试流水线 - 序列化器"""

import uuid
from django.db.models import Q
from rest_framework import serializers
from .models import PipelineRun
from apps.users.serializers import UserSerializer
from apps.projects.models import Project

# 缓存哨兵：区分「尚未查询」与「查询结果为 None」（P5 序列化器查询合并）
_MISSING = object()


class PipelineRunSerializer(serializers.ModelSerializer):
    """流水线运行详情序列化器（自包含：详情页不用来回跳模块）"""
    created_by = UserSerializer(read_only=True)
    project_name = serializers.SerializerMethodField()
    # ── 「第四层」自包含字段 ──
    artifact_preview = serializers.SerializerMethodField()      # 全部产物标题（功能/UI/接口）
    requirement_analysis = serializers.SerializerMethodField()  # 需求分析 AI 原始产出
    writer_model = serializers.SerializerMethodField()         # 本次 writer 模型 + 端点
    resolved_config = serializers.SerializerMethodField()       # UI/接口开关 + 绑定项目解析
    token_usage = serializers.SerializerMethodField()          # A+B 真实 LLM token 用量

    class Meta:
        model = PipelineRun
        fields = [
            'id', 'name', 'project', 'project_name', 'created_by',
            'source', 'input_config', 'status', 'current_stage',
            'progress', 'artifacts', 'error_message', 'options',
            'stage_logs', 'created_at', 'started_at', 'completed_at',
            # 「第四层」自包含字段
            'artifact_preview', 'requirement_analysis', 'writer_model',
            'resolved_config', 'token_usage',
        ]
        read_only_fields = [
            'id', 'status', 'current_stage', 'progress', 'artifacts',
            'error_message', 'created_at', 'started_at', 'completed_at',
        ]

    def get_project_name(self, obj):
        return obj.project.name if obj.project else ''

    # ───────────────────────── 第四层：自包含字段 ─────────────────────────
    def get_artifact_preview(self, obj):
        """全部产物标题（功能用例 / UI用例 / 接口），供详情页内联展开，无需跳转模块。

        功能用例带 steps（直接 TextField）；UI 用例带 description（其步骤挂在 TestScript，
        不在此内联以避免重查询）；接口取 name/method/url。
        """
        arts = obj.artifacts or {}
        preview = {'functional': [], 'ui': [], 'api': []}

        func_ids = arts.get('testcase_ids') or []
        if func_ids:
            from apps.testcases.models import TestCase
            rows = TestCase.objects.filter(id__in=func_ids).values(
                'id', 'title', 'priority', 'status', 'steps'
            )
            preview['functional'] = [
                {
                    'id': r['id'],
                    'title': r['title'],
                    'priority': r['priority'],
                    'status': r['status'],
                    'steps': r['steps'] or '',
                }
                for r in rows
            ]

        ui_ids = arts.get('ui_case_ids') or []
        if ui_ids:
            from apps.ui_automation.models import TestCase as UiTestCase
            rows = UiTestCase.objects.filter(id__in=ui_ids).values(
                'id', 'name', 'priority', 'status', 'description'
            )
            preview['ui'] = [
                {
                    'id': r['id'],
                    'title': r['name'],
                    'priority': r['priority'],
                    'status': r['status'],
                    'description': r['description'] or '',
                }
                for r in rows
            ]

        api_collection_id = arts.get('api_collection_id')
        if api_collection_id:
            from apps.api_testing.models import ApiRequest
            rows = ApiRequest.objects.filter(collection_id=api_collection_id).values(
                'id', 'name', 'method', 'url'
            )
            preview['api'] = [
                {
                    'id': r['id'],
                    'title': r['name'],
                    'method': r['method'],
                    'url': r['url'] or '',
                }
                for r in rows
            ]

        preview['counts'] = {
            'functional': len(preview['functional']),
            'ui': len(preview['ui']),
            'api': len(preview['api']),
            'page_snapshots': arts.get('page_snapshot_count') or 0,
        }
        return preview

    def _get_req_task(self, obj):
        """缓存并复用 TestCaseGenerationTask 查询。

        get_requirement_analysis 与 get_writer_model 都需要按 requirement_task_id
        查同一条 TestCaseGenerationTask（并预加载 writer_model_config 外键），
        合并为一次查询并缓存到实例属性，避免详情接口重复打两次库（P5 优化）。
        """
        cached = getattr(obj, '_req_task_cache', _MISSING)
        if cached is not _MISSING:
            return cached
        req_task_id = (obj.artifacts or {}).get('requirement_task_id')
        if not req_task_id:
            obj._req_task_cache = None
            return None
        from apps.requirement_analysis.models import TestCaseGenerationTask
        try:
            task = TestCaseGenerationTask.objects.select_related(
                'writer_model_config'
            ).get(task_id=req_task_id)
        except TestCaseGenerationTask.DoesNotExist:
            task = None
        obj._req_task_cache = task
        return task

    def get_requirement_analysis(self, obj):
        """需求分析阶段 AI 原始产出（generated_test_cases）。"""
        task = self._get_req_task(obj)
        if not task:
            return None
        return task.generated_test_cases or ''

    def get_writer_model(self, obj):
        """本轮 writer 模型名 + 端点域名（确认「这次配对了没」）。"""
        task = self._get_req_task(obj)
        if not task:
            return None
        cfg = task.writer_model_config
        if not cfg:
            return None
        domain = ''
        try:
            from urllib.parse import urlparse
            domain = urlparse(cfg.base_url).netloc or cfg.base_url
        except Exception:
            domain = cfg.base_url
        return {'model_name': cfg.model_name, 'base_url_domain': domain}

    def get_resolved_config(self, obj):
        """运行输入解析：来源/需求/UI/接口开关 + 绑定项目名 + 策略 + 运行选项。

        作为详情页「运行输入摘要」单卡的唯一数据源，替代原分散的输入配置卡 / 运行选项卡。
        """
        cfg = obj.input_config or {}
        ui = cfg.get('ui_automation') or {}
        api = cfg.get('api_scan') or {}

        def _project_info(pid):
            if not pid:
                return {'project_id': None, 'project_name': None}
            try:
                p = Project.objects.get(id=pid)
                return {'project_id': p.id, 'project_name': p.name}
            except Project.DoesNotExist:
                return {'project_id': pid, 'project_name': None}

        out = {
            'source': obj.source,
            'requirement_text': cfg.get('requirement_text') or '',
            'target_url': cfg.get('target_url') or '',
            'ai_instruction': cfg.get('ai_instruction') or '',
            'auto_review': bool((obj.options or {}).get('auto_review', False)),
            'ui_automation': {'enabled': bool(ui.get('enabled')), **_project_info(ui.get('ui_project_id'))},
            'api_scan': {
                'enabled': bool(api.get('enabled')),
                'strategy': (api.get('strategy') or api.get('explore_mode') or 'manual'),
                'target_url': api.get('target_url') or '',
                'has_login_selectors': bool(
                    api.get('username_sel') or api.get('password_sel') or api.get('submit_sel')
                ),
                # 编辑对话框用：提示"已设置凭据，留空不修改"（密文本身永不外泄）
                'has_credentials': bool(api.get('credentials_enc')),
                'page_snapshot_count': (obj.artifacts or {}).get('page_snapshot_count') or 0,
                **_project_info(api.get('api_project_id')),
            },
        }
        return out

    def get_token_usage(self, obj):
        """A+B 真实 LLM token 用量（来自 run.artifacts['token_usage']）。"""
        return (obj.artifacts or {}).get('token_usage')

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
        help_text='需求来源：text(文本需求) / ai_recognition(页面识别：原型或测试地址)',
    )
    requirement_text = serializers.CharField(
        required=False, allow_blank=True,
        help_text='需求文本（source=text 时必填）',
    )
    target_url = serializers.CharField(
        required=False, allow_blank=True,
        help_text='页面 URL（source=ai_recognition 时必填）：原型页面或测试环境地址',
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
        help_text='接口扫描配置（enabled/api_project_id/strategy(manual|ai_explore|swagger)/'
                  'target_url/account/password/reuse_storage_state/domains/'
                  'login_selectors: {username_sel, password_sel, submit_sel} CSS选择器/'
                  'swagger_url(swagger策略)/goal(ai_explore策略)/'
                  'max_depth/max_pages/max_interactions_per_page 探索深度）。'
                  '凭据仅运行时使用，加密落库不持久化明文',
    )
    ui_automation = serializers.JSONField(
        required=False,
        default=dict,
        help_text='UI 自动化用例生成配置（第二批：基于浏览器探索的 page_snapshots 生成真实 UI 用例）。'
                  '第一批暂不处理，配置仅存储。结构：{enabled, ui_project_id}',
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
            raise serializers.ValidationError('页面识别模式下 target_url 不能为空')

        # 接口扫描配置校验（P2-5：存在性 + 可见性）
        api_scan = data.get('api_scan') or {}
        if api_scan.get('enabled'):
            api_project_id = api_scan.get('api_project_id')
            if not api_project_id:
                raise serializers.ValidationError('接口扫描已启用时 api_project_id 不能为空')
            user = self.context['request'].user
            visible = Project.objects.filter(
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

            # 登录选择器校验（可选，提供时须为非空字符串）
            for sel_key in ('username_sel', 'password_sel', 'submit_sel'):
                sel_val = api_scan.get(sel_key)
                if sel_val is not None:
                    if not isinstance(sel_val, str) or not sel_val.strip():
                        raise serializers.ValidationError(
                            f'{sel_key} 必须为非空字符串（CSS 选择器）'
                        )

        # UI 自动化用例生成配置校验（方案A）
        ui_automation = data.get('ui_automation') or {}
        if ui_automation.get('enabled'):
            ui_project_id = ui_automation.get('ui_project_id')
            if not ui_project_id:
                raise serializers.ValidationError('UI 自动化用例生成已启用时 ui_project_id 不能为空')
            user = self.context['request'].user
            visible = Project.objects.filter(
                Q(id=ui_project_id),
                Q(owner=user) | Q(members=user),
            ).exists()
            if not visible:
                raise serializers.ValidationError(
                    f'ui_project_id={ui_project_id} 不存在或当前用户无权访问'
                )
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
                'ui_automation': validated_data.get('ui_automation') or {},
            },
            options={
                'auto_review': validated_data.get('auto_review', True),
            },
            status='created',
            progress=0,
        )


class PipelineRunUpdateSerializer(PipelineRunCreateSerializer):
    """流水线编辑序列化器（仅终态 run 可编辑：failed / created / completed）。

    与创建序列化器复用全部字段校验；差异只在写入策略：
    - 凭据留空 = 沿用上一轮的加密密文（credentials_enc），不回显、不重输；
    - 填了账号/密码 = 重新加密覆盖；
    - 关闭接口扫描 = 同时清掉旧密文，不残留。
    """

    def update(self, instance, validated_data):
        project = Project.objects.get(id=validated_data['project_id'])

        old_scan = (instance.input_config or {}).get('api_scan') or {}
        new_scan = dict(validated_data.get('api_scan') or {})
        account = new_scan.pop('account', None)
        password = new_scan.pop('password', None)

        if new_scan.get('enabled') and (account or password):
            import json as _json
            from apps.api_testing.crypto import VariableCrypto
            new_scan['credentials_enc'] = VariableCrypto().encrypt(
                _json.dumps({'account': account, 'password': password}, ensure_ascii=False)
            )
        elif new_scan.get('enabled') and 'credentials_enc' in old_scan:
            # 留空 = 沿用旧密文（前端密码框不回显，空值表示不修改）
            new_scan['credentials_enc'] = old_scan['credentials_enc']
        else:
            # 未启用接口扫描（或旧 run 从未配过凭据）：不残留密文
            new_scan.pop('credentials_enc', None)

        instance.name = validated_data['name']
        instance.project = project
        instance.source = validated_data['source']
        instance.input_config = {
            'source': validated_data['source'],
            'requirement_text': validated_data.get('requirement_text', ''),
            'target_url': validated_data.get('target_url', ''),
            'ai_instruction': validated_data.get('ai_instruction', ''),
            'api_scan': new_scan,
            'ui_automation': validated_data.get('ui_automation') or {},
        }
        instance.options = {
            'auto_review': validated_data.get('auto_review', True),
        }
        instance.save(update_fields=[
            'name', 'project', 'source', 'input_config', 'options',
        ])
        return instance


class PipelineRunListSerializer(serializers.ModelSerializer):
    """流水线列表（不含 input_config 大字段）"""
    created_by = UserSerializer(read_only=True)
    project_name = serializers.SerializerMethodField()
    # 编排启动对话框用：ai_recognition 流水的目标站点可回退为 UI 基础 URL
    target_url = serializers.SerializerMethodField()

    class Meta:
        model = PipelineRun
        fields = [
            'id', 'name', 'project', 'project_name', 'created_by',
            'source', 'status', 'current_stage', 'progress',
            'target_url',
            'created_at', 'started_at', 'completed_at',
        ]

    def get_target_url(self, obj):
        return (obj.input_config or {}).get('target_url') or ''

    def get_project_name(self, obj):
        return obj.project.name if obj.project else ''
