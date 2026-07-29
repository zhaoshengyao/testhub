"""
API 测试模块 Celery 任务
"""
from celery import shared_task
from django.utils import timezone
import requests
import logging

logger = logging.getLogger(__name__)


@shared_task(name='api_testing.health_check_all_environments')
def health_check_all_environments():
    """对所有配置了 health_check_url 的环境执行健康检查"""
    from apps.api_testing.models import Environment

    environments = Environment.objects.filter(
        health_check_url__isnull=False,
        health_check_url__gt='',  # 非空 URL
    ).exclude(health_check_url='')

    results = {
        'total': environments.count(),
        'healthy': 0,
        'unhealthy': 0,
        'errors': 0,
        'details': [],
    }

    for env in environments:
        try:
            check_url = env.health_check_url
            # 如果没有 health_check_url，尝试用 variables.base_url
            if not check_url and env.variables:
                base_url = env.variables.get('base_url')
                if isinstance(base_url, dict):
                    base_url = base_url.get('currentValue') or base_url.get('value') or ''
                if base_url:
                    check_url = base_url

            if not check_url:
                continue

            # SSRF 防护：仅放行 http/https，拒绝 file:// / gopher:// / ftp:// 等
            try:
                from apps.core.security import validate_url_scheme
                validate_url_scheme(check_url)
            except Exception as exc:  # noqa: BLE001
                env.is_healthy = False
                env.last_health_check = timezone.now()
                env.save(update_fields=['is_healthy', 'last_health_check'])
                results['errors'] += 1
                results['details'].append({
                    'environment_id': env.id,
                    'name': env.name,
                    'error': f'URL 协议不被允许：{exc}',
                    'is_healthy': False,
                })
                logger.warning(
                    "Environment health check skipped (unsafe scheme): %s (id=%s) - %s",
                    env.name, env.id, exc,
                )
                continue

            response = requests.get(
                check_url,
                timeout=10,
                allow_redirects=True,
            )
            is_healthy = response.status_code < 400

            env.is_healthy = is_healthy
            env.last_health_check = timezone.now()
            env.save(update_fields=['is_healthy', 'last_health_check'])

            if is_healthy:
                results['healthy'] += 1
            else:
                results['unhealthy'] += 1

            results['details'].append({
                'environment_id': env.id,
                'name': env.name,
                'url': check_url,
                'status_code': response.status_code,
                'is_healthy': is_healthy,
            })

        except requests.RequestException as exc:
            env.is_healthy = False
            env.last_health_check = timezone.now()
            env.save(update_fields=['is_healthy', 'last_health_check'])
            results['errors'] += 1
            results['details'].append({
                'environment_id': env.id,
                'name': env.name,
                'error': str(exc),
                'is_healthy': False,
            })
            logger.warning(
                "Environment health check failed: %s (id=%s) - %s",
                env.name, env.id, exc,
            )

    logger.info(
        "Environment health check completed: %d healthy, %d unhealthy, %d errors",
        results['healthy'], results['unhealthy'], results['errors'],
    )
    return results


@shared_task(name='api_testing.run_api_collection_execution')
def run_api_collection_execution(execution_id, user_id, environment_id=None):
    """异步执行采集集合（原 execute_and_report 同步逻辑迁移至此）。

    入参均为可序列化 ID：执行记录 + 触发用户（+ 可选 environment）；
    worker 内重新 fetch 并写回 TestExecution 状态，前端轮询该记录即可拿进度与 report_url。
    """
    from django.contrib.auth import get_user_model
    from .models import TestExecution, Environment
    from .execution_engine import ApiExecutionEngine
    from .allure_builder import build_allure_report

    User = get_user_model()

    try:
        execution = TestExecution.objects.get(id=execution_id)
    except TestExecution.DoesNotExist:
        logger.error(f'异步执行失败：TestExecution {execution_id} 不存在')
        return

    try:
        user = User.objects.get(id=user_id)
    except User.DoesNotExist:
        logger.error(f'异步执行失败：触发用户 {user_id} 不存在')
        execution.status = 'FAILED'
        execution.error_message = '触发用户不存在'
        execution.end_time = timezone.now()
        execution.save(update_fields=['status', 'error_message', 'end_time'])
        return

    environment = None
    if environment_id:
        try:
            environment = Environment.objects.get(id=environment_id)
        except Environment.DoesNotExist:
            environment = None

    # 标记执行中（引擎内部最终会置 COMPLETED / FAILED）
    execution.status = 'RUNNING'
    execution.start_time = timezone.now()
    execution.save(update_fields=['status', 'start_time'])

    try:
        suite = execution.test_suite
        engine = ApiExecutionEngine()
        engine.execute_test_suite(
            suite,
            executed_by=user,
            execution=execution,
            environment=environment,
        )

        # 生成 Allure 报告（失败不阻断；report_url 由前端轮询 TestExecution 时按文件存在性得出）
        try:
            build_allure_report(execution)
        except Exception as exc:
            logger.error(f"采集集合执行后生成 Allure 报告失败: {exc}", exc_info=True)
    except Exception as exc:
        logger.error(f'采集集合异步执行失败: {exc}', exc_info=True)
        execution.status = 'FAILED'
        execution.error_message = str(exc)[:2000]
        execution.end_time = timezone.now()
        execution.save(update_fields=['status', 'error_message', 'end_time'])
        raise
