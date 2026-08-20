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

    try:
        from .services import run_phase1
        run_phase1(str(pipeline_run_id))
    except Exception as exc:
        logger.error(f'Pipeline Phase 1 失败: {exc}')
        try:
            run = PipelineRun.objects.get(id=pipeline_run_id)
            # 记录失败时的阶段 key（供前端步骤条定位错误步骤）。
            # 此时 run.status 仍是最后一个执行中的阶段 key（如 'api_analyzing'），
            # 先存档再覆盖为 failed；若 services 已显式标记 failed_stage 则保留。
            arts = run.artifacts or {}
            if not arts.get('failed_stage') and run.status != 'failed':
                arts['failed_stage'] = run.status
                run.artifacts = arts
            run.status = 'failed'
            run.error_message = str(exc)[:2000]
            # 失败也写入时间线，便于用户在详情页看到卡在哪一步
            try:
                from .services import append_stage_log
                append_stage_log(run, f'流水线失败：{str(exc)[:300]}', 'error')
            except Exception:
                pass
            run.save()
        except PipelineRun.DoesNotExist:
            logger.error(f'PipelineRun {pipeline_run_id} 不存在，无法记录失败状态')
        raise
