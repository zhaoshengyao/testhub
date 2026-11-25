from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from django.utils import timezone
from django.db.models import Q
from .models import TestCaseReview, ReviewAssignment, TestCaseReviewComment, ReviewTemplate
from .serializers import (
    TestCaseReviewSerializer, TestCaseReviewCreateSerializer,
    ReviewAssignmentSerializer, TestCaseReviewCommentSerializer, 
    TestCaseReviewCommentCreateSerializer,
    ReviewTemplateSerializer, ReviewTemplateCreateSerializer
)
from apps.testcases.models import TestCase
from apps.users.models import User


class TestCaseReviewViewSet(viewsets.ModelViewSet):
    permission_classes = [permissions.IsAuthenticated]
    
    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update']:
            return TestCaseReviewCreateSerializer
        return TestCaseReviewSerializer
    
    def get_queryset(self):
        queryset = TestCaseReview.objects.select_related('creator').prefetch_related(
            'projects', 'testcases', 'reviewers', 'comments', 'reviewassignment_set__reviewer'
        )

        # 对象级鉴权：仅创建者/评审人/所属项目成员可访问；管理员可见全部
        user = self.request.user
        if not (user.is_staff or user.is_superuser):
            queryset = queryset.filter(
                Q(creator=user)
                | Q(reviewers=user)
                | Q(projects__owner=user)
                | Q(projects__members=user)
            ).distinct()

        # 过滤参数
        project_id = self.request.query_params.get('project', None)
        status_param = self.request.query_params.get('status', None)
        reviewer_id = self.request.query_params.get('reviewer', None)
        
        if project_id:
            queryset = queryset.filter(projects__id=project_id)
        if status_param:
            queryset = queryset.filter(status=status_param)
        if reviewer_id:
            queryset = queryset.filter(reviewers__id=reviewer_id)
            
        return queryset
    
    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)
    
    @action(detail=True, methods=['post'])
    def assign_reviewers(self, request, pk=None):
        """分配评审人员"""
        review = self.get_object()
        reviewer_ids = request.data.get('reviewer_ids', [])
        
        for reviewer_id in reviewer_ids:
            try:
                reviewer = User.objects.get(id=reviewer_id)
                ReviewAssignment.objects.get_or_create(
                    review=review,
                    reviewer=reviewer,
                    defaults={'assigned_at': timezone.now()}
                )
            except User.DoesNotExist:
                continue
                
        return Response({'message': '评审人员分配成功'})
    
    @action(detail=True, methods=['post'])
    def submit_review(self, request, pk=None):
        """提交评审结果"""
        review = self.get_object()
        try:
            assignment = ReviewAssignment.objects.get(
                review=review, 
                reviewer=request.user
            )
            assignment.status = request.data.get('status', 'approved')
            assignment.comment = request.data.get('comment', '')
            assignment.checklist_results = request.data.get('checklist_results', {})
            assignment.reviewed_at = timezone.now()
            assignment.save()
            
            # 检查是否所有评审人都已完成评审
            pending_count = ReviewAssignment.objects.filter(
                review=review, 
                status='pending'
            ).count()
            
            if pending_count == 0:
                # 检查评审结果，如果所有人都通过则设为已通过
                approved_count = ReviewAssignment.objects.filter(
                    review=review, 
                    status='approved'
                ).count()
                total_count = ReviewAssignment.objects.filter(review=review).count()
                
                if approved_count == total_count:
                    review.status = 'approved'
                else:
                    review.status = 'rejected'
                    
                review.completed_at = timezone.now()
                review.save()
                
            return Response({'message': '评审提交成功'})
            
        except ReviewAssignment.DoesNotExist:
            return Response(
                {'error': '您未被分配为此评审的评审人'}, 
                status=status.HTTP_403_FORBIDDEN
            )
    
    @action(detail=False, methods=['get'])
    def my_reviews(self, request):
        """获取我的评审任务"""
        reviews = TestCaseReview.objects.filter(
            reviewers=request.user
        ).select_related('creator').prefetch_related('projects')
        
        serializer = self.get_serializer(reviews, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'], url_path='auto-approve')
    def auto_approve(self, request, pk=None):
        """自动通过评审（pipeline 使用）。

        以指定用户（默认 request.user）作为评审人，
        直接将所有 ReviewAssignment 标记为 approved，
        并将 TestCaseReview 状态设为 approved + completed_at。

        注意：reviewers 是 M2M through ReviewAssignment，
        调用 review.reviewers.add() 会自动创建 ReviewAssignment。

        可选参数:
        - reviewer_id: 指定评审人 ID（默认使用 request.user）
        """
        review = self.get_object()
        reviewer_id = request.data.get('reviewer_id', request.user.id)

        # 确保评审人存在
        try:
            reviewer = User.objects.get(id=reviewer_id)
        except User.DoesNotExist:
            return Response(
                {'error': f'评审人 ID={reviewer_id} 不存在'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 确保评审人已加入（reviewers.add 会自动创建 ReviewAssignment）
        if not ReviewAssignment.objects.filter(review=review, reviewer=reviewer).exists():
            review.reviewers.add(reviewer)

        # 将所有 ReviewAssignment 标记为 approved
        ReviewAssignment.objects.filter(review=review).update(
            status='approved',
            comment='Pipeline 自动通过',
            reviewed_at=timezone.now(),
        )

        # 整体评审设为 approved
        review.status = 'approved'
        review.completed_at = timezone.now()
        review.save()

        return Response({
            'message': '评审自动通过',
            'review_id': review.id,
            'status': review.status,
        })


class TestCaseReviewCommentViewSet(viewsets.ModelViewSet):
    permission_classes = [permissions.IsAuthenticated]
    
    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update']:
            return TestCaseReviewCommentCreateSerializer
        return TestCaseReviewCommentSerializer
    
    def _visible_reviews_q(self, user):
        """当前用户可见的评审范围：创建人 / 评审人 / 关联项目的负责人或成员（管理员全量）。"""
        return (
            Q(review__creator=user)
            | Q(review__reviewers=user)
            | Q(review__projects__owner=user)
            | Q(review__projects__members=user)
        )

    def get_queryset(self):
        review_id = self.request.query_params.get('review', None)
        testcase_id = self.request.query_params.get('testcase', None)

        queryset = TestCaseReviewComment.objects.select_related('author', 'testcase', 'review')

        # 归属过滤（review P3-2）：普通用户仅能看到自己可见评审下的评论
        user = self.request.user
        if not (user.is_staff or user.is_superuser):
            queryset = queryset.filter(self._visible_reviews_q(user)).distinct()

        if review_id:
            queryset = queryset.filter(review_id=review_id)
        if testcase_id:
            queryset = queryset.filter(testcase_id=testcase_id)

        return queryset

    def perform_create(self, serializer):
        # 创建校验（review P3-2）：仅允许对自己可见的评审发表评论，防伪造
        from rest_framework.exceptions import PermissionDenied
        user = self.request.user
        review = serializer.validated_data.get('review')
        if review is not None and not (user.is_staff or user.is_superuser):
            visible = TestCaseReview.objects.filter(
                Q(creator=user) | Q(reviewers=user)
                | Q(projects__owner=user) | Q(projects__members=user),
                id=review.id,
            ).exists()
            if not visible:
                raise PermissionDenied('无权限评论该评审')
        serializer.save(author=self.request.user)


class ReviewTemplateViewSet(viewsets.ModelViewSet):
    permission_classes = [permissions.IsAuthenticated]
    
    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update']:
            return ReviewTemplateCreateSerializer
        return ReviewTemplateSerializer
    
    def get_queryset(self):
        project_id = self.request.query_params.get('project', None)
        queryset = ReviewTemplate.objects.select_related('creator').prefetch_related('project', 'default_reviewers')
        
        if project_id:
            # 系统内置模板不绑定项目，但在按项目选用模板时同样可见
            queryset = queryset.filter(Q(project__id=project_id) | Q(is_builtin=True)).distinct()

        return queryset.filter(is_active=True)

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)

    @staticmethod
    def _reject_builtin(template):
        """系统内置模板只读，禁止通过 API 修改或删除。"""
        if template.is_builtin:
            raise PermissionDenied('系统内置模板不可修改或删除')

    def perform_update(self, serializer):
        self._reject_builtin(serializer.instance)
        super().perform_update(serializer)

    def perform_destroy(self, instance):
        self._reject_builtin(instance)
        super().perform_destroy(instance)