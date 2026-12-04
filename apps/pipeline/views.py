"""AI 测试流水线 - 视图"""

from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.response import Response
from django.utils import timezone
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

# 允许强制终止的运行中状态（queued 是 retry 原子占位后的等待领取态）
RUNNING_STATUS = (
    'queued', 'created', 'analyzing', 'writing_cases', 'browser_exploring',
    'generating_ui_cases', 'api_analyzing', 'reviewing',
)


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
        qs = PipelineRun.objects.filter(
            created_by=self.request.user
        ).select_related('created_by', 'project').order_by('-created_at')
        # 编排启动对话框按项目筛选（URL 回退链需要该项目的历史 run）
        project = self.request.query_params.get('project')
        if project and str(project).isdigit():
            qs = qs.filter(project_id=int(project))
        return qs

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

        原子占位（P0-4）：读状态→改状态→投任务三步合一——用条件 UPDATE 把
        RERUNNABLE_STATUS 的记录一次性翻到 queued，rows==1 才是领取成功；
        并发双击/双标签页只有一个请求能翻转并投递，杜绝同一 run 跑两遍。

        - failed / created：保留 artifacts，worker 按阶段幂等续跑；
        - completed：先在事务内清空上一轮产物，再从头生成；
        - 运行中（含 queued）不允许重跑。
        """
        from django.db import transaction
        from .services import clear_pipeline_artifacts

        run = self.get_object()

        # 先在事务外读一次旧状态（仅用于判断是否清空产物），领取权由下面的
        # 条件 UPDATE 裁决——SQLite 无行锁，条件 UPDATE 是跨后端可靠的原子占位。
        was_completed = (run.status == 'completed')
        old_artifacts = dict(run.artifacts or {})

        with transaction.atomic():
            # 只有当前处于可重跑状态才能翻到 queued；rows==0 说明被并发请求
            # 抢先领取或状态已变，本次拒绝。UPDATE ... WHERE 跨 SQLite/MySQL 原子。
            updated = PipelineRun.objects.filter(
                pk=run.pk, status__in=RERUNNABLE_STATUS,
            ).update(
                status='queued', current_stage='', error_message='', progress=0,
                stage_logs=[], started_at=None,
                # 入队即刷心跳：僵尸判定的 pending 判据以它为基准。
                # 不刷的话 created_at 还是很久以前的老值，刚入队的 run 会被立刻误判。
                last_heartbeat=timezone.now(),
            )
            if updated == 0:
                current = PipelineRun.objects.filter(pk=run.pk).values_list('status', flat=True).first()
                return Response(
                    {'detail': f'当前状态「{current}」不允许重新运行（可能已在执行中）'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            run = PipelineRun.objects.get(pk=run.pk)
            if was_completed:
                # 选项 C：已完成重跑 → 同一事务内清空产物，清理失败整体回滚，
                # 不会出现"状态已重置但产物残缺"。
                clear_pipeline_artifacts(old_artifacts)
                run.artifacts = {}
            else:
                arts = run.artifacts or {}
                arts.pop('failed_stage', None)
                run.artifacts = arts
            run.save(update_fields=['artifacts'])

        # 仅透传 run.id；凭据由 worker 从加密 input_config 解密
        run_pipeline_phase1.delay(str(run.id))

        return Response(PipelineRunSerializer(run).data)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        """强制终止运行中的流水线（P0-5 分两步第一步）。

        写 artifacts.cancel_requested=True 标志，worker 在下一个阶段边界检查后停止
        后续阶段。不 terminate worker 进程（避免DB半写），阶段内长 LLM 调用会自然
        结束——这是「强制终止」而非瞬时中断，心跳+僵尸巡检作为后续增强。

        仅运行中状态可终止；终态返回 400。条件 UPDATE 保证幂等。
        """
        from django.db import transaction
        from django.utils import timezone

        with transaction.atomic():
            run = self.get_object()
            if run.status not in RUNNING_STATUS:
                return Response(
                    {'detail': f'当前状态「{run.status}」不可终止（已结束）'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            arts = run.artifacts or {}
            arts['cancel_requested'] = True
            arts['cancelled_at'] = timezone.now().isoformat()
            run.artifacts = arts
            run.current_stage = '已终止（等待worker停止）'
            # 追加一条取消日志（append_stage_log 只改内存，这里显式 save）
            from .services import append_stage_log
            append_stage_log(run, '用户请求强制终止流水线，worker 将在下一阶段边界停止', 'warning')
            run.save(update_fields=['artifacts', 'current_stage', 'stage_logs'])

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
