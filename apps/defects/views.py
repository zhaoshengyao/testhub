from rest_framework import viewsets, status, filters
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from django.utils import timezone
from django.db.models import Count, Q

from .models import Defect, DefectComment, DefectHistory
from .serializers import (
    DefectSerializer, DefectCreateSerializer,
    DefectCommentSerializer, DefectHistorySerializer,
)
from .permissions import (
    IsDefectReporterOrAssigneeOrAdmin,
    CanDeleteDefect, CanAssignDefect,
)


class DefectViewSet(viewsets.ModelViewSet):
    """缺陷 ViewSet"""
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['project', 'status', 'severity', 'priority', 'assignee', 'created_by', 'category']
    search_fields = ['title', 'description']
    ordering_fields = ['created_at', 'updated_at', 'priority', 'severity']

    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update']:
            return DefectCreateSerializer
        return DefectSerializer

    def get_queryset(self):
        queryset = Defect.objects.select_related(
            'project', 'created_by', 'assignee', 'testcase', 'version'
        ).prefetch_related('comments')

        # 对象级鉴权：仅创建者/指派人/所属项目成员可访问；管理员可见全部
        user = self.request.user
        if not (user.is_staff or user.is_superuser):
            queryset = queryset.filter(
                Q(created_by=user)
                | Q(assignee=user)
                | Q(project__owner=user)
                | Q(project__members=user)
            ).distinct()

        # 额外过滤
        project_id = self.request.query_params.get('project')
        if project_id:
            queryset = queryset.filter(project_id=project_id)

        return queryset

    def perform_create(self, serializer):
        defect = serializer.save(created_by=self.request.user)
        # 记录创建历史
        DefectHistory.objects.create(
            defect=defect, field='status', old_value='', new_value='open',
            changed_by=self.request.user
        )

    def perform_update(self, serializer):
        old_instance = Defect.objects.get(pk=serializer.instance.pk)
        new_instance = serializer.save()

        # 记录变更历史
        tracked_fields = ['status', 'severity', 'priority', 'assignee', 'title']
        for field in tracked_fields:
            old_val = str(getattr(old_instance, f'{field}_id', getattr(old_instance, field, '')) or '')
            new_val = str(getattr(new_instance, f'{field}_id', getattr(new_instance, field, '')) or '')
            if old_val != new_val:
                DefectHistory.objects.create(
                    defect=new_instance, field=field,
                    old_value=old_val, new_value=new_val,
                    changed_by=self.request.user
                )

    @action(detail=True, methods=['post'], permission_classes=[CanAssignDefect])
    def assign(self, request, pk=None):
        """指派缺陷"""
        defect = self.get_object()
        assignee_id = request.data.get('assignee_id')
        if not assignee_id:
            return Response({'error': 'assignee_id is required'}, status=status.HTTP_400_BAD_REQUEST)

        from apps.users.models import User
        try:
            assignee = User.objects.get(id=assignee_id)
        except User.DoesNotExist:
            return Response({'error': 'User not found'}, status=status.HTTP_404_NOT_FOUND)

        old_assignee = defect.assignee
        defect.assignee = assignee
        defect.save()

        DefectHistory.objects.create(
            defect=defect, field='assignee',
            old_value=str(old_assignee.id if old_assignee else ''),
            new_value=str(assignee.id),
            changed_by=request.user
        )

        serializer = self.get_serializer(defect)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def change_status(self, request, pk=None):
        """变更缺陷状态"""
        defect = self.get_object()
        new_status = request.data.get('status')
        comment = request.data.get('comment', '')

        valid_statuses = [s[0] for s in Defect.STATUS_CHOICES]
        if new_status not in valid_statuses:
            return Response({'error': f'Invalid status. Valid: {valid_statuses}'}, status=status.HTTP_400_BAD_REQUEST)

        old_status = defect.status
        defect.status = new_status

        # 自动设置解决/关闭时间
        now = timezone.now()
        if new_status == 'resolved' and not defect.resolved_at:
            defect.resolved_at = now
        elif new_status == 'closed' and not defect.closed_at:
            defect.closed_at = now
        elif new_status == 'reopened':
            defect.resolved_at = None
            defect.closed_at = None

        defect.save()

        # 记录历史
        DefectHistory.objects.create(
            defect=defect, field='status',
            old_value=old_status, new_value=new_status,
            changed_by=request.user
        )

        # 添加评论（如果有）
        if comment:
            DefectComment.objects.create(
                defect=defect, author=request.user, content=comment
            )

        serializer = self.get_serializer(defect)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def my_defects(self, request):
        """我报告的缺陷"""
        queryset = self.get_queryset().filter(created_by=request.user)
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def assigned_to_me(self, request):
        """指派给我的缺陷"""
        queryset = self.get_queryset().filter(assignee=request.user)
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def statistics(self, request):
        """缺陷统计"""
        queryset = self.get_queryset()

        project_id = request.query_params.get('project')
        if project_id:
            queryset = queryset.filter(project_id=project_id)

        total = queryset.count()
        by_status = queryset.values('status').annotate(count=Count('id'))
        by_severity = queryset.values('severity').annotate(count=Count('id'))
        by_priority = queryset.values('priority').annotate(count=Count('id'))

        return Response({
            'total': total,
            'by_status': {item['status']: item['count'] for item in by_status},
            'by_severity': {item['severity']: item['count'] for item in by_severity},
            'by_priority': {item['priority']: item['count'] for item in by_priority},
        })

    @action(detail=False, methods=['post'], permission_classes=[CanDeleteDefect])
    def batch_delete(self, request):
        """批量删除（仅管理员）"""
        ids = request.data.get('ids', [])
        if not ids:
            return Response({'error': 'ids is required'}, status=status.HTTP_400_BAD_REQUEST)

        deleted, _ = Defect.objects.filter(id__in=ids).delete()
        return Response({'deleted': deleted})

    @action(detail=True, methods=['get'])
    def history(self, request, pk=None):
        """获取缺陷变更历史"""
        defect = self.get_object()
        history = defect.history_records.select_related('changed_by').all()
        serializer = DefectHistorySerializer(history, many=True)
        return Response(serializer.data)


class DefectCommentViewSet(viewsets.ModelViewSet):
    """缺陷评论 ViewSet"""
    serializer_class = DefectCommentSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = DefectComment.objects.select_related('author', 'defect')
        defect_id = self.request.query_params.get('defect')
        if defect_id:
            queryset = queryset.filter(defect_id=defect_id)
        return queryset

    def perform_create(self, serializer):
        serializer.save(author=self.request.user)
