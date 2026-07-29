"""AI 测试流水线 - 视图"""

from rest_framework import viewsets, status, permissions
from rest_framework.response import Response
from .models import PipelineRun
from .serializers import (
    PipelineRunSerializer, PipelineRunCreateSerializer, PipelineRunListSerializer,
)
from .tasks import run_pipeline_phase1


class PipelineRunViewSet(viewsets.ModelViewSet):
    """流水线运行 ViewSet"""
    permission_classes = [permissions.IsAuthenticated]

    def get_serializer_class(self):
        if self.action == 'create':
            return PipelineRunCreateSerializer
        if self.action == 'list':
            return PipelineRunListSerializer
        return PipelineRunSerializer

    def get_queryset(self):
        return PipelineRun.objects.filter(
            created_by=self.request.user
        ).select_related('created_by', 'project').order_by('-created_at')

    def create(self, request, *args, **kwargs):
        """创建并启动流水线"""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # 凭据已由 serializer.create 加密为 credentials_enc 落库（不存明文），
        # worker 从 input_config 解密使用；Celery broker 仅透传 run.id，杜绝明文泄露。
        run = serializer.save()

        # 启动 Celery 任务（仅传 run.id；凭据在 worker 内从加密 input_config 解密）
        run_pipeline_phase1.delay(str(run.id))

        # 返回创建结果（用详情序列化器）
        result = PipelineRunSerializer(run).data
        return Response(result, status=status.HTTP_201_CREATED)
