# -*- coding: utf-8 -*-
"""安全扫描 API（方案 §6.1.1 权限要求）。

所有 ViewSet 的 ``get_queryset`` 都按"用户是项目 owner 或 member"过滤，
对齐 ``apps/api_testing/views.py`` 的范式 —— 本模块的 ``Finding.raw`` 含源码片段，
泄漏等于给攻击者送地图，权限过滤不是可选项。
"""
from django.db import models as django_models
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import serializers as drf_serializers
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.core import long_task as lt
from apps.core import tool_registry
from apps.core.pagination import StandardPagination
from apps.projects.models import Project, ProjectEnvironment

from .models import ENGINE_API_SECURITY, ApiSecurityRule, Finding, FindingIgnore, ScanRun, ScanTask
from .serializers import (
    ApiSecurityRuleSerializer,
    FindingDetailSerializer,
    FindingIgnoreSerializer,
    FindingListSerializer,
    FindingStatusUpdateSerializer,
    ScanRunSerializer,
    ScanTaskSerializer,
)
from .services import MODULE, SEVERITY_KEYS
from .tasks import resolve_task_time_limits, run_security_scan_task


def _parse_expires_at(raw):
    """把请求里的 ``expires_at`` 解析为 aware datetime（``None``/空 → ``None``）。

    ⚠️ 必须走 DRF 字段解析，不能像历史代码那样把 ``request.data`` 的**字符串**
    直接赋给模型字段：``save()`` 虽然能正常落库（DB 层会做类型转换），
    但**内存中的实例仍持有字符串** → 紧接着读 ``instance.effective``
    （内部比较 ``expires_at < now()``）就会 ``TypeError: '<' not supported
    between instances of 'str' and 'datetime.datetime'``。
    这个 bug 之前在库里躺了很久没暴露，只因为当时没有任何代码读 ``expires_at``。
    """
    if raw in (None, ''):
        return None
    try:
        return drf_serializers.DateTimeField().to_internal_value(raw)
    except Exception as exc:  # noqa: BLE001 —— DRF 各字段异常类型不统一，统一转 400
        raise ValueError(f'过期时间格式非法：{raw!r}') from exc


def _visible_projects(user):
    """用户可见的项目（owner 或 member）。"""
    return Project.objects.filter(
        django_models.Q(owner=user) | django_models.Q(members=user)
    ).distinct()


class ScanTaskViewSet(viewsets.ModelViewSet):
    """扫描任务 CRUD + 执行。"""
    serializer_class = ScanTaskSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['project', 'target_type']
    search_fields = ['name', 'description']

    def get_queryset(self):
        return ScanTask.objects.filter(
            project__in=_visible_projects(self.request.user)
        ).select_related('project', 'environment', 'created_by').order_by('-updated_at')

    @action(detail=True, methods=['post'])
    def execute(self, request, pk=None):
        """发起一次扫描（异步，longrun 队列）。"""
        task = self.get_object()
        is_api_target = task.target_type == ScanTask.TARGET_API

        engines = request.data.get('engines') or task.engines or []
        if is_api_target:
            # 接口安全**不走子进程引擎**（见 services.run_scan 的分派说明），
            # 因此不要求 engines 非空；非 api 目标仍然必须显式选引擎。
            engines = [ENGINE_API_SECURITY]
        elif not engines:
            return Response({'detail': '未指定扫描引擎'}, status=400)

        # semgrep / npm audit 都是 CPU 大户，同项目并发会把机器打满并拖慢彼此
        if ScanRun.objects.filter(
            project=task.project, status__in=(ScanRun.STATUS_PENDING, ScanRun.STATUS_RUNNING),
        ).exists():
            return Response({'detail': '该项目已有扫描在执行中，请等待完成'}, status=400)

        config_snapshot = {
            'target_type': task.target_type,
            'engines': engines,
            'scan_path': request.data.get('scan_path', task.scan_path or '.'),
            'config': request.data.get('config', task.config or {}),
            'paths': request.data.get('paths', {}),
        }

        if is_api_target:
            api_error = self._build_api_snapshot(request, task, config_snapshot)
            if api_error:
                return Response({'detail': api_error}, status=400)

        run = ScanRun.objects.create(
            task=task,
            project=task.project,
            config_snapshot=config_snapshot,
            status=ScanRun.STATUS_PENDING,
            trigger_type=ScanRun.TRIGGER_MANUAL,
            created_by=request.user,
        )
        # 清掉上一轮残留的 CANCEL 哨兵（如果用户在取消后又重试；同 run_id 复用时也安全）
        lt.clear_cancel_flag(lt.get_run_dir(MODULE, run.id))
        # 硬上限兜底（方案 §3.1）：Windows --pool=solo 下 soft_time_limit 不可靠，
        # 真正的卡死检测靠 last_heartbeat + mark_zombie_runs
        soft_limit, hard_limit = resolve_task_time_limits(run)
        run_security_scan_task.apply_async(
            args=[run.id], soft_time_limit=soft_limit, time_limit=hard_limit,
        )
        serializer = ScanRunSerializer(run, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @staticmethod
    def _build_api_snapshot(request, task, config_snapshot):
        """把接口安全测试的参数写进快照，返回错误文案（``''`` 表示通过）。

        生产环境在这里**先拦一次**是为了即时反馈（用户点完就知道为什么不行）；
        ``services.run_api_security_scan`` 里还会再拦一次 —— 定时触发的 Run
        不经过本视图，那道才是真正的防线。
        """
        task_config = task.config or {}

        request_ids = []
        for raw_id in (request.data.get('api_request_ids') or task_config.get('api_request_ids') or []):
            try:
                request_ids.append(int(raw_id))
            except (TypeError, ValueError):
                return f'非法的接口 ID：{raw_id!r}'
        if not request_ids:
            return '接口安全测试必须选择至少一个待测接口'

        environment_id = request.data.get('environment_id') or task.environment_id
        if not environment_id:
            return '接口安全测试必须指定目标环境'

        allow_production = bool(request.data.get('allow_production', False))
        environment = ProjectEnvironment.objects.filter(
            id=environment_id, project=task.project,
        ).first()
        if environment is None:
            return '目标环境不存在或不属于该项目'
        if getattr(environment, 'is_production', False) and not allow_production:
            return '生产环境禁止执行接口安全测试（如确需执行，请显式勾选"允许生产环境"）'

        config_snapshot.update({
            'api_request_ids': request_ids,
            'rule_ids': [
                x for x in (request.data.get('rule_ids') or task_config.get('rule_ids') or [])
                if str(x).strip()
            ],
            'environment_id': environment.id,
            # 危险规则（如命令注入探测）必须显式放行 —— 默认 False，前端二次确认
            'allow_dangerous': bool(request.data.get('allow_dangerous', False)),
            'allow_production': allow_production,
            'delay': request.data.get('delay', task_config.get('delay', 0.2)),
            'compare_baseline': request.data.get(
                'compare_baseline', task_config.get('compare_baseline', True),
            ),
        })
        return ''


class ScanRunViewSet(viewsets.ModelViewSet):
    """扫描执行记录（只读 + 取消）。"""
    serializer_class = ScanRunSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['project', 'task', 'status', 'trigger_type']
    # 'post' 保留给 cancel 自定义动作；默认 create 被下面的 create() 覆盖为 405
    http_method_names = ['get', 'post', 'head', 'options']

    def get_queryset(self):
        return ScanRun.objects.filter(
            project__in=_visible_projects(self.request.user)
        ).select_related('project', 'task', 'created_by').order_by('-created_at')

    def create(self, request, *args, **kwargs):
        """禁止直接创建 ScanRun：执行记录只能由 ``ScanTask.execute()`` 生成，
        否则可绕过并发保护与任务派发，写入一条永不执行的"幽灵"记录。"""
        from rest_framework.exceptions import MethodNotAllowed
        raise MethodNotAllowed('POST', detail='扫描执行记录不可直接创建，请通过任务执行接口发起')

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        """请求取消：写 CANCEL 哨兵文件（执行引擎检测到后杀子进程树）。"""
        run = self.get_object()
        if run.status not in (ScanRun.STATUS_PENDING, ScanRun.STATUS_RUNNING):
            return Response({'detail': '当前状态不可取消'}, status=400)

        lt.request_cancel(MODULE, run.id)
        if run.status == ScanRun.STATUS_PENDING:
            run.status = ScanRun.STATUS_CANCELLED
            run.finished_at = timezone.now()
            run.save(update_fields=['status', 'finished_at'])
        return Response({'detail': '已请求取消'})


class FindingViewSet(viewsets.ModelViewSet):
    """漏洞列表 / 详情 / 加白。

    ⚠️ ``raw``（含源码片段）只在详情接口返回，列表一律用 FindingListSerializer。

    ⚠️ **两种视图语义并存**（C 方案，见 ``docs/Finding跨次去重语义调研_2026-09-15.md``）：

    ====================  ======================  ================================
    视图                  语义                    触发
    ====================  ======================  ================================
    扫描快照               "这次扫描发现了什么"     ``?run=<id>``，**不去重**
    问题清单               "项目现在有哪些问题"     默认，**按 fingerprint 聚合**
    ====================  ======================  ================================

    落库始终是"每次扫描一份观测快照"（`(run, fingerprint)`），跨次去重只在**查询层**做 ——
    这样 ``raw`` 里每次扫描的真实证据包不会被合并销毁，``?run=`` 视图也不会失真。
    """
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['project', 'run', 'engine', 'severity', 'status']
    search_fields = ['title', 'target', 'location', 'rule_id', 'cve']
    # 'post' 必须保留：ignore 自定义动作是 POST。默认 create 由下面覆盖为 405
    # （历史 bug：此处漏了 'post'，导致「加入白名单」一直 405 不可用）。
    http_method_names = ['get', 'post', 'patch', 'head', 'options']

    def get_serializer_class(self):
        # 列表不返回 raw（方案 §6.1.1 第 3 条）
        if self.action == 'retrieve':
            return FindingDetailSerializer
        if self.action in ('update', 'partial_update'):
            # PATCH 只允许改 status；project/run/fingerprint 等绝不可被改写
            return FindingStatusUpdateSerializer
        return FindingListSerializer

    def create(self, request, *args, **kwargs):
        """漏洞只能由扫描产生，不接受直接创建。"""
        from rest_framework.exceptions import MethodNotAllowed
        raise MethodNotAllowed('POST', detail='漏洞记录由扫描结果产生，不支持直接创建')

    def get_queryset(self):
        return Finding.objects.filter(
            project__in=_visible_projects(self.request.user)
        ).select_related('run', 'project').order_by('-first_seen_at')

    # ------------------------------------------------------------------ #
    # C 方案：跨次去重（「问题清单」视图）
    # ------------------------------------------------------------------ #

    def _dedup_enabled(self) -> bool:
        """当前请求是否按 fingerprint 聚合。

        - ``?run=<id>`` → **扫描快照视图**，保留该次扫描的全部行；
        - ``?dedup=0``  → 显式关闭本开关（排查 / 导出 / 对比统计口径用）；
        - 其余（默认）  → 聚合。
        """
        if self.request.query_params.get('run'):
            return False
        raw = self.request.query_params.get('dedup')
        if raw is None:
            return True
        return str(raw).strip().lower() not in ('0', 'false', 'no')

    def filter_queryset(self, queryset):
        """先让 django-filter 在**行级**筛选，再聚合 —— 顺序不能反。

        若在 ``get_queryset`` 里聚合，则"按严重度筛选"会发生在一个已经丢弃了
        非代表行的集合上：某问题最新一次是 low、上一次是 high 时，筛 high 会**整条消失**
        （它的 high 观测行已被聚合丢掉）。先筛后聚合才符合直觉。

        只对 ``list`` 聚合：``retrieve`` / ``patch`` / ``ignore`` 都按主键定位，
        去重会让非代表行（历史观测）变成 404。
        """
        filtered = super().filter_queryset(queryset)
        if self.action == 'list' and self._dedup_enabled():
            return self._apply_dedup(filtered)
        return filtered

    def _apply_dedup(self, qs):
        """每个 fingerprint 只保留**组内最新一次观测**那一行。

        代表行取 ``Max(id)``（= 最近一次扫描落库的那行），并挂两个组内统计注解：
        ``seen_count``（出现过几次）、``group_first_seen_at``（组内最早一次发现时间）。
        后者是必要的 —— 行级 ``first_seen_at`` 是 ``auto_now_add``，
        对代表行而言它就是"最近一次观测时间"，直接当"首次发现"展示会误导。
        """
        grouped = qs.order_by().values('fingerprint').annotate(
            mid=django_models.Max('id'),
        )
        # 相关子查询：按 fingerprint 把组内统计挂回代表行（单页 ≤100 行，成本可接受）
        gstat = (
            qs.order_by().values('fingerprint')
            .annotate(
                seen=django_models.Count('id'),
                first=django_models.Min('first_seen_at'),
            )
            .filter(fingerprint=django_models.OuterRef('fingerprint'))
        )
        return (
            Finding.objects.filter(id__in=django_models.Subquery(grouped.values('mid')))
            .select_related('run', 'project')
            .annotate(
                seen_count=django_models.Subquery(gstat.values('seen')[:1]),
                group_first_seen_at=django_models.Subquery(gstat.values('first')[:1]),
            )
        )

    @action(detail=True, methods=['post'])
    def ignore(self, request, pk=None):
        """把该漏洞加入白名单（按 fingerprint，跨次扫描持续生效）。"""
        finding = self.get_object()
        reason = request.data.get('reason') or FindingIgnore.REASON_FALSE_POSITIVE
        if reason not in dict(FindingIgnore.REASON_CHOICES):
            return Response({'detail': '非法的原因值'}, status=400)

        # 注意：不能用 update_or_create + defaults 里引用 created —— created 要等调用返回后才存在。
        # 这里显式先查后写，created_by 只在首次创建时落库。
        try:
            expires_at = _parse_expires_at(request.data.get('expires_at'))
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=400)
        ignore = FindingIgnore.objects.filter(
            project=finding.project, fingerprint=finding.fingerprint,
        ).first()
        created = ignore is None
        if created:
            ignore = FindingIgnore(
                project=finding.project, fingerprint=finding.fingerprint,
                created_by=request.user,
            )
        ignore.reason = reason
        ignore.note = request.data.get('note', '')
        ignore.expires_at = expires_at
        ignore.save()

        # 同 fingerprint 的历史漏洞一并置为已忽略（同一问题不重复打扰）。
        # ⚠️ 只有白名单**当下仍然生效**才这么做：若 expires_at 传了一个过去的时间，
        # 这条白名单此刻就已失效，顺手把历史漏洞压成 ignored 会让它们凭空消失。
        updated = 0
        if ignore.effective:
            updated = Finding.objects.filter(
                project=finding.project, fingerprint=finding.fingerprint,
            ).exclude(status=Finding.STATUS_IGNORED).update(status=Finding.STATUS_IGNORED)

        return Response({
            'detail': '已加入白名单',
            'ignore_id': ignore.id,
            'created': created,
            'findings_updated': updated,
            'effective': ignore.effective,
        })

    @action(detail=False, methods=['get'])
    def statistics(self, request):
        """按严重度/引擎/状态聚合计数（列表页顶部概览用）。

        ``?run=<id>`` → 扫描快照口径（按行计数）；默认 → 问题清单口径
        （**按 fingerprint 去重**，同一问题扫 10 次仍只算 1 条）。
        两种口径都返回 ``raw_total``（原始行数），便于解释数字差异。
        """
        qs = self.get_queryset()
        for key in ('project', 'run'):
            val = request.query_params.get(key)
            if val:
                qs = qs.filter(**{key: val})

        dedup = self._dedup_enabled()
        raw_total = qs.count()
        scoped = self._apply_dedup(qs) if dedup else qs

        by_severity = {k: 0 for k in SEVERITY_KEYS}
        rows = scoped.values('severity').order_by().annotate(n=django_models.Count('id'))
        for row in rows:
            by_severity[row['severity']] = row['n']

        by_engine = {
            row['engine']: row['n']
            for row in scoped.values('engine').order_by().annotate(n=django_models.Count('id'))
        }
        by_status = {
            row['status']: row['n']
            for row in scoped.values('status').order_by().annotate(n=django_models.Count('id'))
        }
        return Response({
            'total': scoped.count(),
            #: 原始行数（= 各次扫描观测条数之和），供口径对比
            'raw_total': raw_total,
            'dedup': dedup,
            'by_severity': by_severity,
            'by_engine': by_engine,
            'by_status': by_status,
        })

    def update(self, request, *args, **kwargs):
        """PATCH ``status`` 的作用域与「加入白名单」对齐 —— **跨 fingerprint 全量生效**。

        同一个问题（同一 fingerprint）的 N 次观测是一个整体：若只改被点的那一行，
        列表按指纹聚合后仍会显示旧状态（代表行是**另一行**），用户会以为"改了没用"。
        故与 ``ignore`` 保持对称，并在响应里回报影响行数。
        """
        partial = kwargs.pop('partial', False)
        finding = self.get_object()
        serializer = self.get_serializer(finding, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        new_status = serializer.validated_data.get('status') or finding.status

        updated = Finding.objects.filter(
            project=finding.project, fingerprint=finding.fingerprint,
        ).exclude(status=new_status).update(
            status=new_status, updated_at=timezone.now(),
        )

        data = {
            'id': finding.id,
            'status': new_status,
            'status_display': dict(Finding.STATUS_CHOICES).get(new_status, new_status),
            'findings_updated': updated,
        }
        # 该问题仍在生效的白名单里 → 下次扫描依旧会落成 ignored，先提醒，免得用户困惑
        if new_status != Finding.STATUS_IGNORED:
            still_ignored = FindingIgnore.objects.filter(
                project=finding.project, fingerprint=finding.fingerprint,
            )
            if any(item.effective for item in still_ignored):
                data['warning'] = '该问题仍在生效的白名单中，下次扫描仍会落为「已忽略」'
        return Response(data)


class FindingIgnoreViewSet(viewsets.ModelViewSet):
    """漏洞白名单。"""
    serializer_class = FindingIgnoreSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['project', 'reason']

    def get_queryset(self):
        return FindingIgnore.objects.filter(
            project__in=_visible_projects(self.request.user)
        ).select_related('project', 'created_by').order_by('-created_at')

    def perform_destroy(self, instance):
        """删除白名单时，把被它压住的漏洞恢复为 open（否则漏洞永久消失在视野里）。"""
        Finding.objects.filter(
            project=instance.project, fingerprint=instance.fingerprint,
            status=Finding.STATUS_IGNORED,
        ).update(status=Finding.STATUS_OPEN)
        instance.delete()

class ApiSecurityRuleViewSet(viewsets.ModelViewSet):
    """接口安全规则库。内置规则（is_builtin）只读不可删。"""
    serializer_class = ApiSecurityRuleSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    # 注意：这里**必须**把前端会传的过滤字段都声明出来 —— DjangoFilterBackend
    # 对未声明的查询参数是静默忽略，不会报错，前端筛选会「看起来生效但实际没过滤」。
    filterset_fields = ['category', 'risk_level', 'is_active', 'is_builtin', 'project']
    search_fields = ['name', 'description']

    def get_queryset(self):
        user = self.request.user
        visible = _visible_projects(user)
        # 全局内置规则（project is null）对所有人可见；项目自定义规则按成员过滤
        return ApiSecurityRule.objects.filter(
            django_models.Q(project__isnull=True) | django_models.Q(project__in=visible)
        ).select_related('project').order_by('category', 'name')

    def perform_destroy(self, instance):
        if instance.is_builtin:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('内置规则不可删除，可设为停用')
        instance.delete()

    def update(self, request, *args, **kwargs):
        """内置规则只读，仅允许切换 is_active（启用/停用）；其余字段改动一律拒绝。"""
        instance = self.get_object()
        if instance.is_builtin:
            extra = set(request.data.keys()) - {'is_active'}
            if extra:
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied(
                    f'内置规则只读，仅可启停（is_active）；不允许修改：{", ".join(sorted(extra))}')
        return super().update(request, *args, **kwargs)


class SecurityToolViewSet(viewsets.ViewSet):
    """工具健康面板数据源（方案 §6.4）。

    消费 ``apps.core.tool_registry``，显示各引擎是否可用、版本。
    **不可用的工具必须写明原因**，不允许静默 —— 用户看到"无漏洞"时
    要能区分"真的没问题"和"工具根本没跑起来"。
    """
    permission_classes = [IsAuthenticated]

    def list(self, request):
        from .adapters import ADAPTERS
        probe = request.query_params.get('probe', 'true').lower() in ('1', 'true', 'yes')
        items = []
        for engine, adapter in ADAPTERS.items():
            info = tool_registry.resolve(adapter.tool, probe=probe)
            items.append({
                'engine': engine,
                'display': adapter.display,
                'tool': adapter.tool,
                'available': info.available,
                'version': info.version,
                'path': info.path,
                'resolved_by': info.resolved_by,
                'purpose': info.purpose,
                'notes': info.notes,
                'error': info.error,
                'target_types': list(adapter.target_types),
            })
        # 能力边界显式标注（方案 §6.4：不掩盖、不假装已有）
        return Response({
            'tools': items,
            'notices': [
                '本系统不做运行时渗透探测（DAST 未启用），仅覆盖 SAST / SCA / 密钥泄露 / 接口安全规则测试。',
                'Node SCA 依赖 npm，无 Node 环境时自动降级为"未启用"。',
                'pip-audit 需要联网查询漏洞库，离线环境会降级。',
            ],
        })
