# -*- coding: utf-8 -*-
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.core.pagination import StandardPagination

from .models import AutomationFlowRun, AutomationReport
from .serializers import (
    AutomationFlowCreateSerializer,
    AutomationFlowRunSerializer,
)
from . import services


class AutomationFlowViewSet(viewsets.ModelViewSet):
    """自动化编排 API。

    鉴权（方案 3.9）：登录即可查看本人/项目相关 flow；
    confirm-defects / generate-final-report / retry / cancel 限创建人与管理员。
    """

    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    serializer_class = AutomationFlowRunSerializer
    http_method_names = ['get', 'post', 'delete', 'head', 'options']

    def get_queryset(self):
        qs = AutomationFlowRun.objects.select_related(
            'project', 'creator', 'api_environment', 'source_run'
        ).prefetch_related('reports')
        if self.request.user.is_staff or self.request.user.is_superuser:
            return qs
        return qs.filter(
            project__members=self.request.user) | qs.filter(creator=self.request.user)

    def retrieve(self, request, *args, **kwargs):
        """详情：附加 can_operate（创建人/管理员，B5 D4）供前端收敛操作按钮。"""
        flow = self.get_object()
        data = AutomationFlowRunSerializer(flow, context={'request': request}).data
        data['can_operate'] = (
            flow.creator_id == request.user.id
            or request.user.is_staff or request.user.is_superuser)
        return Response(data)

    def create(self, request, *args, **kwargs):
        serializer = AutomationFlowCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            flow = services.create_flow(
                user=request.user,
                project_id=data['project_id'],
                case_ids=data['case_ids'],
                case_allocations=data.get('case_allocations'),
                api_environment_id=data.get('api_environment_id'),
                source_run_id=data.get('source_run_id'),
                ui_base_url=data.get('ui_base_url') or '',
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
