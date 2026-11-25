"""AI 测试流水线 - Celery 任务"""

import logging
from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=0, name='apps.pipeline.run_pipeline_phase1')
def run_pipeline_phase1(self, pipeline_run_id):
    """Phase 1 Celery 任务：需求分析 → 写用例 → 自动评审 →（可选）接口扫描。

    凭据不通过 broker 明文透传：仅传 pipeline_run_id，worker 内从加密的
    input_config（credentials_enc）解密使用。

    失败时记录错误信息并标记 failed。幂等由 services.run_phase1 保证
    （已完成 / 已有产物时直接返回，不会重复写入），故不做盲目重试——
    配置缺失等确定性错误重试必然再次失败，只会放大开销。
    """
    # 关键修复：每个任务用「全新」DB 连接。
    # Windows + SQLite WAL 多进程（runserver + celery worker）场景下，worker 启动时
    # 若恰逢 runserver 持有 WAL 写锁，打开的连接可能被 SQLite 判为只读并被连接池缓存；
    # 之后所有任务复用该只读连接，一写就报 "attempt to write a readonly database"。
    # 关闭后首次 ORM 访问会重新触发 connection_created 信号设置 WAL，拿到可写连接
    # （与 manage.py shell 每次新建可写连接的行为一致）。
    from django.db import connection
    connection.close()

    from .models import PipelineRun
    # 陈旧任务收口（P1-8）：run 已被删除时按 no-op 处理，不再打 7 次
    # DoesNotExist ERROR，也不触发 Celery 重试噪音。
    if not PipelineRun.objects.filter(id=pipeline_run_id).exists():
        logger.warning(f'PipelineRun {pipeline_run_id} 已不存在，任务按 no-op 结束')
        return

    from django.utils import timezone
    from .services import PipelineCancelled

    try:
        from .services import run_phase1
        run_phase1(str(pipeline_run_id))
    except PipelineCancelled as exc:
        # 用户强制终止：记录终止状态，不再标记为普通失败、不重抛。
        logger.info(f'Pipeline Phase 1 已被用户终止: {exc}')
        run = PipelineRun.objects.filter(id=pipeline_run_id).first()
        if run:
            arts = run.artifacts or {}
            arts.pop('cancel_requested', None)
            run.artifacts = arts
            run.status = 'failed'
            run.current_stage = '已终止'
            run.error_message = str(exc)[:2000]
            run.completed_at = timezone.now()
            try:
                from .services import append_stage_log
                append_stage_log(run, '流水线已被用户终止', 'warning')
            except Exception:
                pass
            run.save()
        return
    except Exception as exc:
        logger.error(f'Pipeline Phase 1 失败: {exc}')
        try:
            # 条件更新：只有仍处于「运行中」状态的 run 才被标 failed。
            # 若用户已 retry（status=created/queued）或已终态，旧任务异常延迟
            # 到达时不再覆盖新状态、不写错误的 failed_stage。
            run = PipelineRun.objects.filter(
                id=pipeline_run_id,
                status__in=('analyzing', 'writing_cases', 'browser_exploring',
                            'generating_ui_cases', 'api_analyzing', 'reviewing'),
            ).first()
            if run is None:
                logger.warning(
                    f'PipelineRun {pipeline_run_id} 状态已变更，跳过失败兜底（避免覆盖新状态）')
                return
            # 记录失败时的阶段 key（供前端步骤条定位错误步骤）
            arts = run.artifacts or {}
            if not arts.get('failed_stage'):
                arts['failed_stage'] = run.status
                run.artifacts = arts
            run.status = 'failed'
            run.error_message = str(exc)[:2000]
            run.completed_at = timezone.now()
            try:
                from .services import append_stage_log
                append_stage_log(run, f'流水线失败：{str(exc)[:300]}', 'error')
            except Exception:
                pass
            run.save()
        except Exception as inner:
            logger.error(f'记录 PipelineRun {pipeline_run_id} 失败状态时出错: {inner}')
        raise
