"""AI 测试流水线 - 视图"""

from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.response import Response
from .models import PipelineRun
from .serializers import (
    PipelineRunSerializer, PipelineRunCreateSerializer, PipelineRunListSerializer,
    PipelineRunUpdateSerializer,
)
from .tasks import run_pipeline_phase1
from backend.celery import app as celery_app

# 允许重新运行（重跑）的终态：失败 / 卡住未启动 / 已完成
# （已完成走选项 C：清空上一轮真实产物后从零重跑）
RERUNNABLE_STATUS = ('failed', 'created', 'completed')


class PipelineRunViewSet(viewsets.ModelViewSet):
    """流水线运行 ViewSet"""
    permission_classes = [permissions.IsAuthenticated]

    def get_serializer_class(self):
        if self.action == 'create':
            return PipelineRunCreateSerializer
        if self.action == 'list':
            return PipelineRunListSerializer
        if self.action in ('update', 'partial_update'):
            return PipelineRunUpdateSerializer
        return PipelineRunSerializer

    def get_queryset(self):
        return PipelineRun.objects.filter(
            created_by=self.request.user
        ).select_related('created_by', 'project').order_by('-created_at')

    def update(self, request, *args, **kwargs):
        """编辑流水线配置（PUT）。仅终态可编辑：运行中改配置会让正在跑的
        worker 读到新旧混合状态，直接 400。"""
        run = self.get_object()
        if run.status not in RERUNNABLE_STATUS:
            return Response(
                {'detail': f'当前状态「{run.status}」不允许编辑，仅失败 / 卡住 / 已完成可编辑'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        super().update(request, *args, **kwargs)
        # PipelineRunUpdateSerializer 是普通 Serializer，其 .data 只是输入字段；
        # 与 create 一致，落库后用详情序列化器重输出（含 resolved_config 等派生字段）。
        run.refresh_from_db()
        return Response(PipelineRunSerializer(run).data)

    def perform_update(self, serializer):
        serializer.save()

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

    @action(detail=True, methods=['post'])
    def retry(self, request, pk=None):
        """重新运行（重跑）流水线。

        允许重跑的状态：
        - failed / created：保留 artifacts，交给 services.run_phase1 的幂等守卫从失败处续跑，
          已生成的用例 / 评审不会被重复创建。
        - completed（选项 C）：先清空上一轮真实产物（功能用例 / UI 用例 / 自动评审 /
          接口集合 / 需求生成任务），再从头重新生成，避免新旧产物叠加。
        - 运行中不允许重跑。

        清空逻辑只按 run.artifacts 记录的 ID 精准删除本运行创造的记录，
        绝不全量删除；每个删除独立容错（缺字段 / 记录已不存在均跳过）。
        """
        from .services import clear_pipeline_artifacts

        run = self.get_object()
        if run.status not in RERUNNABLE_STATUS:
            return Response(
                {'detail': f'当前状态「{run.status}」不允许重新运行，仅失败 / 卡住 / 已完成可重跑'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        old_artifacts = dict(run.artifacts or {})
        was_completed = (run.status == 'completed')

        run.status = 'created'
        run.current_stage = ''
        run.error_message = ''
        run.progress = 0
        # 清空运行时间线与开始时间
        run.stage_logs = []
        run.started_at = None

        if was_completed:
            # 选项 C：已完成重跑 → 清空上一轮真实产物，从零重跑
            clear_pipeline_artifacts(old_artifacts)
            run.artifacts = {}

        run.save(update_fields=[
            'status', 'current_stage', 'error_message', 'progress',
            'stage_logs', 'started_at', 'artifacts',
        ])

        # 仅透传 run.id；凭据由 worker 从加密 input_config 解密
        run_pipeline_phase1.delay(str(run.id))

        return Response(PipelineRunSerializer(run).data)

    @action(detail=False, methods=['get'])
    def health(self, request):
        """探测 Celery Worker 与 Redis Broker 健康状态。

        用于前端详情页提示「重跑是否会有响应」。
        - Redis：用 celery 自带 broker 连接探活（socket 超时 1s，跨平台可靠 bound，
          不依赖额外 redis 客户端，也不在线程里强杀——Windows 下无法杀线程）。
        - Worker：先 celery control.ping（timeout=1），有任一 worker 回复即在线。
          若 ping 超时（solo pool worker 正在跑长任务时无法响应控制消息），
          退回查 Redis `unacked` 哈希：有任务在 unacked 说明 worker 正在处理，
          仍算"在线（忙碌）"——避免把正常执行中的流水线误报为离线。
        任何异常都被吞掉并返回 False，保证该接口永不在 UI 加载时卡死。
        """
        import concurrent.futures
        from django.conf import settings

        def _probe():
            redis_ok = False
            worker_ok = False
            busy = False
            try:
                # broker_connection 复用 celery 配置，socket 超时确保 1s 内返回或抛错
                with celery_app.broker_connection() as conn:
                    conn.ensure_connection(max_retries=0, timeout=1)
                redis_ok = True
            except Exception:
                redis_ok = False
            try:
                replies = celery_app.control.ping(timeout=1.0)
                if replies:
                    worker_ok = True
            except Exception:
                worker_ok = False
            # ping 超时/无回应：查 unacked 是否有任务在处理
            if not worker_ok and redis_ok:
                try:
                    # 直接用 celery broker 同一个 Redis 连接查 unacked
                    # broker_connection 是 amqp/redis 抽象；用底层 _redis 客户端最稳
                    with celery_app.broker_connection() as conn:
                        # amqp 协议没有 unacked；redis 协议下 conn.channel().client 是 StrictRedis
                        chan = conn.channel()
                        client = getattr(chan, 'client', None) or getattr(conn, 'client', None)
                        if client is not None and hasattr(client, 'hlen'):
                            if client.hlen('unacked') > 0:
                                worker_ok = True
                                busy = True
                except Exception:
                    pass
            return {'redis': redis_ok, 'worker': worker_ok, 'busy': busy}

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                future = ex.submit(_probe)
                # 整体硬超时 2s：即便探测线程内部阻塞（极端 broker 卡死），
                # 主请求也必然返回，绝不拖垮详情页加载。
                result = future.result(timeout=2.0)
        except Exception:
            result = {'redis': False, 'worker': False}
        return Response(result)
