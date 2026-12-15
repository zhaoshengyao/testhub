# -*- coding: utf-8 -*-
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.core.pagination import StandardPagination

from .models import AutomationFlowRun, AutomationReport
from .serializers import (
    AutomationFlowCreateSerializer,
    AutomationFlowRunSerializer,
    AutomationFlowRunListSerializer,
    AutomationFlowScheduleSerializer,
)
from . import services


def annotate_round_no(qs):
    """同一项目内按创建顺序的轮次号（第 N 轮）。

    用标量子查询而非窗口注解：外层再按状态/项目筛选时轮次不受影响
    （同项目内 created_at 并列时以 id 兜底，保证序号稳定）。
    """
    round_sq = Subquery(
        AutomationFlowRun.objects.filter(
            project_id=OuterRef('project_id'),
        ).filter(
            Q(created_at__lt=OuterRef('created_at'))
            | Q(created_at=OuterRef('created_at'), id__lte=OuterRef('id')),
        ).values('project_id').annotate(c=Count('id')).values('c')[:1],
        output_field=IntegerField(),
    )
    return qs.annotate(round_no=round_sq)


class AutomationFlowViewSet(viewsets.ModelViewSet):
    """自动化编排 API。

    鉴权（方案 3.9）：登录即可查看本人/项目相关 flow；
    confirm-defects / generate-final-report / retry / cancel 限创建人与管理员。
    """

    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    serializer_class = AutomationFlowRunSerializer
    http_method_names = ['get', 'post', 'delete', 'head', 'options']

    def get_serializer_class(self):
        # 列表用瘦身版（不含 artifacts/stage_logs，响应从 ~5MB 降到 KB 级）
        if self.action == 'list':
            return AutomationFlowRunListSerializer
        return AutomationFlowRunSerializer

    def get_queryset(self):
        qs = AutomationFlowRun.objects.select_related(
            'project', 'creator', 'api_environment', 'source_run'
        ).prefetch_related('reports')
        status = self.request.query_params.get('status')
        if status == 'active':
            # 与前端 ACTIVE_STATUSES 同口径：排队/前置态 + 运行态合集
            qs = qs.filter(status__in=[
                AutomationFlowRun.STATUS_CREATED, AutomationFlowRun.STATUS_QUEUED,
                *AutomationFlowRun.STATUS_RUNNING,
            ])
        elif status:
            qs = qs.filter(status=status)
        project = self.request.query_params.get('project')
        if project:
            qs = qs.filter(project_id=project)
        qs = annotate_round_no(qs)
        if self.request.user.is_staff or self.request.user.is_superuser:
            return qs
        return qs.filter(
            project__members=self.request.user) | qs.filter(creator=self.request.user)

    def retrieve(self, request, *args, **kwargs):
        """详情：附加 can_operate（创建人/管理员，B5 D4）供前端收敛操作按钮；
        case_map 兼容历史数据——缺失 title 的条目按核心用例补齐，供用例映射表展示。"""
        flow = self.get_object()
        data = AutomationFlowRunSerializer(flow, context={'request': request}).data
        data['can_operate'] = (
            flow.creator_id == request.user.id
            or request.user.is_staff or request.user.is_superuser)
        cm = ((data.get('artifacts') or {}).get('case_map') or {})
        missing_ids = [int(k) for k, v in cm.items()
                       if isinstance(v, dict) and not v.get('title') and str(k).isdigit()]
        if missing_ids:
            from apps.testcases.models import TestCase as CoreTestCase
            titles = dict(CoreTestCase.objects.filter(id__in=missing_ids)
                          .values_list('id', 'title'))
            for k, v in cm.items():
                if isinstance(v, dict) and not v.get('title') and str(k).isdigit():
                    v['title'] = titles.get(int(k)) or f'核心用例-{k}'
            data['artifacts']['case_map'] = cm
        return Response(data)

    def create(self, request, *args, **kwargs):
        serializer = AutomationFlowCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        # 编排互斥：同项目同时只允许一个编排运行。并行批次会同时开多个浏览器
        # 挤爆本机资源（页面加载慢→元素等待超时误报），共享登录 session 也互相干扰
        busy_exists = AutomationFlowRun.objects.filter(
            project_id=data['project_id'],
            status__in=[AutomationFlowRun.STATUS_QUEUED, *AutomationFlowRun.STATUS_RUNNING],
        ).exists()
        if busy_exists:
            return Response(
                {'detail': '该项目已有编排正在运行，请等待其完成（或取消）后再启动新编排'},
                status=status.HTTP_400_BAD_REQUEST)
        try:
            flow = services.create_flow(
                user=request.user,
                project_id=data['project_id'],
                case_ids=data['case_ids'],
                case_allocations=data.get('case_allocations'),
                api_environment_id=data.get('api_environment_id'),
                source_run_id=data.get('source_run_id'),
                ui_base_url=data.get('ui_base_url') or '',
                login_username=data.get('login_username') or '',
                login_password=data.get('login_password') or '',
                execution_config=data.get('execution_config') or {},
            )
            services.enqueue_flow(flow)
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        out = AutomationFlowRunSerializer(flow, context={'request': request}).data
        return Response(out, status=status.HTTP_201_CREATED)

    def destroy(self, request, *args, **kwargs):
        flow = self.get_object()
        if flow.creator_id != request.user.id and not (
                request.user.is_staff or request.user.is_superuser):
            return Response({'detail': '仅创建人或管理员可删除'}, status=status.HTTP_403_FORBIDDEN)
        if flow.status in (AutomationFlowRun.STATUS_QUEUED, AutomationFlowRun.STATUS_ALLOCATING,
                           AutomationFlowRun.STATUS_GENERATING_UI, AutomationFlowRun.STATUS_GENERATING_API,
                           AutomationFlowRun.STATUS_EXECUTING, AutomationFlowRun.STATUS_REPORTING_INITIAL,
                           AutomationFlowRun.STATUS_REPORTING_FINAL):
            return Response({'detail': '流程运行中，请先取消再删除'}, status=status.HTTP_400_BAD_REQUEST)
        flow.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _require_owner(self, request, flow):
        if flow.creator_id != request.user.id and not (
                request.user.is_staff or request.user.is_superuser):
            return Response({'detail': '仅创建人或管理员可执行此操作'}, status=status.HTTP_403_FORBIDDEN)
        return None

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        flow = self.get_object()
        denied = self._require_owner(request, flow)
        if denied:
            return denied
        ok = services.request_cancel(flow)
        return Response({'detail': '已请求取消' if ok else '流程已完成，无需取消'})

    @action(detail=True, methods=['post'])
    def retry(self, request, pk=None):
        flow = self.get_object()
        denied = self._require_owner(request, flow)
        if denied:
            return denied
        # 与 create 相同的编排互斥：同项目存在其他运行态编排时禁止重跑
        busy_exists = AutomationFlowRun.objects.filter(
            project_id=flow.project_id,
            status__in=[AutomationFlowRun.STATUS_QUEUED, *AutomationFlowRun.STATUS_RUNNING],
        ).exclude(id=flow.id).exists()
        if busy_exists:
            return Response(
                {'detail': '该项目已有编排正在运行，请等待其完成（或取消）后再重跑'},
                status=status.HTTP_400_BAD_REQUEST)
        try:
            flow = services.retry_flow(flow, request.user)
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(AutomationFlowRunSerializer(flow, context={'request': request}).data)

    @action(detail=True, methods=['get'])
    def reports(self, request, pk=None):
        flow = self.get_object()
        reports = AutomationReport.objects.filter(flow=flow).order_by('version')
        return Response([{
            'version': r.version,
            'summary': r.summary,
            'content': r.content,
            'generated_by': getattr(r.generated_by, 'username', None),
            'created_at': r.created_at,
            'updated_at': r.updated_at,
        } for r in reports])

    @action(detail=True, methods=['get'])
    def defects(self, request, pk=None):
        """B4：待确认缺陷清单（详情页确认面板数据源）。"""
        flow = self.get_object()
        return Response(services.list_flow_defects(flow))

    @action(detail=True, methods=['get'])
    def self_heal_audits(self, request, pk=None):
        """WP4：自愈回写审计清单（AI 自动登记/复用元素的记录）。"""
        flow = self.get_object()
        audits = flow.self_heal_audits.all()[:200]
        return Response([{
            'id': a.id,
            'action': a.action,
            'action_display': a.get_action_display(),
            'element_id': a.element_id,
            'element_name': getattr(a.element, 'name', '') if a.element else '',
            'step_id': a.step_id,
            'strategy': a.strategy,
            'locator_value': a.locator_value,
            'page_path': a.page_path,
            'step_desc': a.step_desc,
            'reverted': a.reverted,
            'created_at': a.created_at,
        } for a in audits])

    @action(detail=True, methods=['post'])
    def revert_self_heal(self, request, pk=None):
        """WP4：回滚一条自愈回写。create→删元素+步骤还原待绑定；reuse→仅解绑步骤。"""
        flow = self.get_object()
        denied = self._require_owner(request, flow)
        if denied:
            return denied
        try:
            result = services.revert_self_heal_audit(
                flow, int(request.data.get('audit_id') or 0))
        except (TypeError, ValueError) as exc:
            return Response({'detail': str(exc)},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response(result)

    @action(detail=True, methods=['get'])
    def binding_items(self, request, pk=None):
        """人工绑定面板：待绑定 UI 步骤 + 项目元素候选（含推荐）。"""
        flow = self.get_object()
        return Response(services.list_binding_items(flow))

    @action(detail=True, methods=['post'])
    def bind_steps(self, request, pk=None):
        """人工绑定：批量把元素绑到 UI 步骤，清除 [需人工绑定] 标记。"""
        flow = self.get_object()
        denied = self._require_owner(request, flow)
        if denied:
            return denied
        try:
            result = services.bind_manual_elements(
                flow, request.data.get('bindings'))
        except ValueError as exc:
            return Response({'detail': str(exc)},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response(result)

    @action(detail=True, methods=['post'])
    def confirm_defects(self, request, pk=None):
        """B4：缺陷确认（勾选→有效，未勾选→删除）。"""
        flow = self.get_object()
        denied = self._require_owner(request, flow)
        if denied:
            return denied
        try:
            result = services.confirm_defects(
                flow, request.user,
                defect_ids=request.data.get('defect_ids') or [],
                comment=request.data.get('comment', ''),
            )
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)

    @action(detail=True, methods=['post'])
    def generate_final_report(self, request, pk=None):
        """B4：终版报告（仅待确认状态；含缺陷确认统计）。"""
        flow = self.get_object()
        denied = self._require_owner(request, flow)
        if denied:
            return denied
        try:
            flow = services.generate_final_report(
                flow, request.user, comment=request.data.get('comment', ''))
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(AutomationFlowRunSerializer(flow, context={'request': request}).data)


class AutomationFlowScheduleViewSet(viewsets.ModelViewSet):
    """编排定时调度 API（WP7）：到点自动用快照配置重跑编排。

    create 语义：从模板 run（template_run，可为 null 但必须有 allocation/ui_base_url
    等入参）快照触发配置；pause/resume 推进 next_run_time。
    """

    permission_classes = [IsAuthenticated]
    serializer_class = AutomationFlowScheduleSerializer
    http_method_names = ['get', 'post', 'put', 'patch', 'delete', 'head', 'options']
    pagination_class = StandardPagination

    def get_queryset(self):
        from .models import AutomationFlowSchedule
        qs = AutomationFlowSchedule.objects.select_related(
            'project', 'created_by', 'last_flow')
        project = self.request.query_params.get('project')
        if project:
            qs = qs.filter(project_id=project)
        if self.request.user.is_staff or self.request.user.is_superuser:
            return qs
        return qs.filter(project__members=self.request.user) | qs.filter(created_by=self.request.user)

    def perform_create(self, serializer):
        from .models import AutomationFlowSchedule
        schedule = serializer.save(created_by=self.request.user)
        # 从模板 run 快照触发配置（前端可不传快照字段，只传 template_run）
        template = schedule.template_run
        if template is not None:
            updates = []
            if not schedule.allocation and template.allocation:
                schedule.allocation = template.allocation
                updates.append('allocation')
            if not schedule.ui_base_url and template.ui_base_url:
                schedule.ui_base_url = template.ui_base_url
                updates.append('ui_base_url')
            if not schedule.input_config and template.input_config:
                schedule.input_config = template.input_config
                updates.append('input_config')
            if not schedule.execution_config and template.execution_config:
                schedule.execution_config = template.execution_config
                updates.append('execution_config')
            if schedule.api_environment_id is None and template.api_environment_id:
                schedule.api_environment_id = template.api_environment_id
                updates.append('api_environment_id')
            if schedule.source_pipeline_run_id is None and template.source_run_id:
                schedule.source_pipeline_run_id = template.source_run_id
                updates.append('source_pipeline_run')
            if not schedule.project_id:
                schedule.project = template.project
                updates.append('project')
            if updates:
                schedule.save(update_fields=updates)
        schedule.next_run_time = schedule.calculate_next_run()
        schedule.save(update_fields=['next_run_time', 'updated_at'])

    def perform_update(self, serializer):
        schedule = serializer.save()
        schedule.next_run_time = schedule.calculate_next_run()
        schedule.save(update_fields=['next_run_time', 'updated_at'])

    def destroy(self, request, *args, **kwargs):
        schedule = self.get_object()
        if schedule.created_by_id != request.user.id and not (
                request.user.is_staff or request.user.is_superuser):
            return Response({'detail': '仅创建人或管理员可删除'}, status=status.HTTP_403_FORBIDDEN)
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['post'])
    def pause(self, request, pk=None):
        schedule = self.get_object()
        schedule.status = 'PAUSED'
        schedule.save(update_fields=['status', 'updated_at'])
        return Response({'detail': '已暂停', 'status': schedule.status})

    @action(detail=True, methods=['post'])
    def resume(self, request, pk=None):
        schedule = self.get_object()
        schedule.status = 'ACTIVE'
        schedule.next_run_time = schedule.calculate_next_run()
        schedule.save(update_fields=['status', 'next_run_time', 'updated_at'])
        return Response({'detail': '已启用', 'status': schedule.status,
                         'next_run_time': schedule.next_run_time})

    @action(detail=True, methods=['post'])
    def trigger_now(self, request, pk=None):
        """手动立即触发一次（触发后照常推进 next_run_time）。"""
        schedule = self.get_object()
        if schedule.created_by_id != request.user.id and not (
                request.user.is_staff or request.user.is_superuser):
            return Response({'detail': '仅创建人或管理员可触发'}, status=status.HTTP_403_FORBIDDEN)
        try:
            flow = services.trigger_schedule(schedule)
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'detail': '已触发', 'flow_id': str(flow.id), 'status': flow.status})
