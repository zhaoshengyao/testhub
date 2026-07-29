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
    from .models import PipelineRun

    try:
        from .services import run_phase1
        run_phase1(str(pipeline_run_id))
    except Exception as exc:
        logger.error(f'Pipeline Phase 1 失败: {exc}')
        try:
            run = PipelineRun.objects.get(id=pipeline_run_id)
            run.status = 'failed'
            run.error_message = str(exc)[:2000]
            run.save()
        except PipelineRun.DoesNotExist:
            logger.error(f'PipelineRun {pipeline_run_id} 不存在，无法记录失败状态')
        raise
