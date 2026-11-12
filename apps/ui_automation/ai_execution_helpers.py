# -*- coding: utf-8 -*-
"""
AI 执行任务共享辅助函数。

将 AICaseViewSet.run() 和 AIExecutionRecordViewSet.run_adhoc() 中
大量重复的闭包和后处理逻辑收敛到此处，消除约 300 行重复代码。
"""
import logging
import os
import shutil
import threading
import time
from datetime import datetime

from asgiref.sync import sync_to_async
from django.db import connection, DatabaseError
from django.utils import timezone

logger = logging.getLogger(__name__)


def create_safe_save():
    """
    创建一个带重试机制的 safe_save 函数。
    用于后台线程中安全保存 Django model 实例。
    """
    def safe_save(record, update_fields=None, max_retries=3):
        for attempt in range(max_retries):
            try:
                record.save(update_fields=update_fields)
                return True
            except (DatabaseError, Exception) as e:
                error_str = str(e)
                if '2006' in error_str or 'MySQL server has gone away' in error_str or '0' == error_str:
                    if attempt < max_retries - 1:
                        logger.warning(f"数据库连接失败 (尝试 {attempt + 1}/{max_retries}): {e}")
                        try:
                            connection.close()
                        except Exception as ce:
                            logger.warning(f"Failed to close DB connection during retry: {ce}")
                        time.sleep(0.5)
                        continue
                    else:
                        logger.error(f"数据库保存失败，已达最大重试次数: {e}")
                        raise
                else:
                    logger.error(f"数据库保存失败: {e}")
                    raise
        return False

    return safe_save


def create_on_analysis_complete(execution_record, safe_save):
    """创建 on_analysis_complete 异步回调。"""
    async def on_analysis_complete(planned_tasks):
        execution_record.planned_tasks = planned_tasks
        execution_record.logs += "任务分析完成，开始执行...\n"
        await sync_to_async(safe_save)(execution_record, update_fields=['planned_tasks', 'logs'])
    return on_analysis_complete


def create_on_step_update(execution_record, safe_save):
    """创建 on_step_update 异步回调。"""
    async def on_step_update(step_info):
        try:
            if step_info.get('type') == 'log':
                content = step_info.get('content')
                if content:
                    execution_record.logs += content
                    await sync_to_async(safe_save)(execution_record, update_fields=['logs'])
                return

            task_id = step_info.get('task_id')
            status_val = step_info.get('status')
            logger.info(f"DEBUG: on_step_update received: task_id={task_id}, status={status_val}")

            if task_id and status_val:
                updated = False
                if execution_record.planned_tasks:
                    for task in execution_record.planned_tasks:
                        if str(task['id']) == str(task_id):
                            old_status = task.get('status', 'pending')
                            task['status'] = status_val
                            updated = True
                            logger.info(f"DEBUG: Updated task {task_id} from {old_status} to {status_val}")
                            break
                if updated:
                    await sync_to_async(safe_save)(execution_record, update_fields=['planned_tasks'])
                else:
                    logger.warning(
                        f"DEBUG: Task ID {task_id} not found in planned_tasks: {execution_record.planned_tasks}")
        except Exception as e:
            logger.error(f"更新步骤状态失败: {e}", exc_info=True)
    return on_step_update


def process_gif_recording(execution_record, enable_gif=True):
    """
    处理 GIF 录制文件。
    在执行完成后查找生成的 GIF 文件并保存路径到数据库。

    enable_gif=False 时直接跳过：既避免误挂上一轮残留的 agent_history.gif，
    也避免刷出无意义的 "GIF file not found" 告警。
    """
    if not enable_gif:
        execution_record.gif_path = None
        logger.info("⏭️ GIF 录制已关闭，跳过 GIF 处理")
        return

    try:
        from django.conf import settings

        default_gif_path = os.path.join(os.getcwd(), 'agent_history.gif')

        if os.path.exists(default_gif_path):
            gif_dir = os.path.join(settings.MEDIA_ROOT, 'ai_recording')
            os.makedirs(gif_dir, exist_ok=True)

            timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
            safe_case_name = "".join(
                [c if c.isalnum() or c in (' ', '_', '-') else '_' for c in execution_record.case_name])
            new_gif_filename = f"{safe_case_name}_{timestamp}.gif"
            new_gif_path = os.path.join(gif_dir, new_gif_filename)

            shutil.move(default_gif_path, new_gif_path)

            relative_path = f'media/ai_recording/{new_gif_filename}'
            execution_record.gif_path = relative_path

            logger.info(f"✅ GIF recording saved to: {relative_path}")
        else:
            logger.warning(f"⚠️ GIF file not found at: {default_gif_path}")
    except Exception as e:
        logger.warning(f"⚠️ Failed to process GIF recording: {e}")


def auto_mark_completed_tasks(execution_record):
    """
    自动标记已完成的任务。
    通过分析执行历史和当前任务状态，自动标记那些已经执行但未被标记完成的任务。
    """
    try:
        initial_completed = 0
        initial_pending = 0
        if execution_record.planned_tasks:
            initial_completed = len([t for t in execution_record.planned_tasks if t.get('status') == 'completed'])
            initial_pending = len([t for t in execution_record.planned_tasks if t.get('status') == 'pending'])
            logger.info(f"📊 Before auto-mark: {initial_completed} completed, {initial_pending} pending tasks")

        if execution_record.status == 'passed' and execution_record.planned_tasks:
            auto_marked_count = 0
            for task in execution_record.planned_tasks:
                if task.get('status') == 'pending':
                    task['status'] = 'completed'
                    auto_marked_count += 1
                    logger.info(f"🔒 Auto-marked task {task['id']} as completed")

            if auto_marked_count > 0:
                logger.info(f"✨ Auto-marked {auto_marked_count} tasks as completed")
            else:
                logger.info("📋 No pending tasks needed auto-marking")
    except Exception as e:
        logger.warning(f"⚠️ Failed to auto-mark completed tasks: {e}")


def run_ai_execution_task(
    execution_record,
    task_description,
    stop_signals,
    *,
    execution_mode='text',
    enable_gif=True,
):
    """
    在后台线程中执行 AI 自动化任务。

    此函数封装了 AICaseViewSet.run() 和 AIExecutionRecordViewSet.run_adhoc()
    共享的全部执行逻辑，包括：
    - 数据库连接管理
    - safe_save 重试机制
    - should_stop 信号检测
    - on_analysis_complete / on_step_update 回调
    - run_full_process_sync 调用
    - 执行结果处理（状态更新、步骤提取、GIF 处理、自动标记）
    - 异常处理和清理

    Args:
        execution_record: AIExecutionRecord 实例
        task_description: 任务描述文本
        stop_signals: 全局 STOP_SIGNALS 字典
        execution_mode: 执行模式 ('text' / 'vision')
        enable_gif: 是否启用 GIF 录制
    """
    from .ai_agent import run_full_process_sync
    from .views import extract_step_info

    # 注册停止信号
    stop_signals[execution_record.id] = False

    # 关闭旧连接，避免子线程共享主线程的连接
    try:
        connection.close()
    except Exception as e:
        logger.warning(f"Failed to close DB connection: {e}")

    # 允许在后台线程中使用同步 ORM
    os.environ['DJANGO_ALLOW_ASYNC_UNSAFE'] = 'true'

    safe_save = create_safe_save()

    # 定义异步 should_stop
    async def should_stop_async():
        if stop_signals.get(execution_record.id, False):
            return True
        await sync_to_async(execution_record.refresh_from_db)()
        return execution_record.status == 'stopped'

    # 定义同步 should_stop（用于最后检查）
    def should_stop_sync():
        if stop_signals.get(execution_record.id, False):
            return True
        execution_record.refresh_from_db()
        return execution_record.status == 'stopped'

    on_analysis_complete = create_on_analysis_complete(execution_record, safe_save)
    on_step_update = create_on_step_update(execution_record, safe_save)

    try:
        history = run_full_process_sync(
            task_description,
            analysis_callback=on_analysis_complete,
            step_callback=on_step_update,
            should_stop=should_stop_async,
            execution_mode=execution_mode,
            enable_gif=enable_gif,
            case_name=task_description[:50] if task_description else "Adhoc Task",
        )

        # 检查是否是手动停止
        if should_stop_sync():
            execution_record.status = 'stopped'
            execution_record.logs += "\n[System] 任务已由用户停止。"
        else:
            # 依据规划任务清单如实判定：全部完成才算 passed。
            # 此前无条件置 passed，模型一次 goto + auto-mark 就能让"什么都没做"的
            # 执行记录显示成功——明细打勾与结论自相矛盾。
            planned = execution_record.planned_tasks or []
            pending = [t for t in planned if t.get('status') != 'completed']
            if planned and pending:
                execution_record.status = 'failed'
                detail = '；'.join(
                    f"#{t['id']} {str(t.get('description', ''))[:40]}"
                    for t in pending
                )
                execution_record.logs += (
                    f"\n[系统] 执行结束：{len(pending)}/{len(planned)} 个规划任务未完成"
                    f"（{detail}），判定为失败。"
                )
                logger.warning(
                    f"⚠️ Execution {execution_record.id}: {len(pending)}/{len(planned)} "
                    f"planned tasks not completed -> status=failed")
            else:
                execution_record.status = 'passed'
                execution_record.logs += "\n执行完成。"

            if execution_record.planned_tasks:
                total_tasks = len(execution_record.planned_tasks)
                completed_tasks = len(
                    [t for t in execution_record.planned_tasks if t.get('status') == 'completed'])
                pending_tasks = len([t for t in execution_record.planned_tasks if t.get('status') == 'pending'])
                logger.info(
                    f"🏁 Task completion summary: {completed_tasks}/{total_tasks} tasks completed, {pending_tasks} pending")

        execution_record.end_time = timezone.now()
        execution_record.duration = (execution_record.end_time - execution_record.start_time).total_seconds()

        # 格式化 history 为步骤列表
        steps = []
        if history:
            if hasattr(history, 'steps'):
                steps = [extract_step_info(s, i) for i, s in enumerate(history.steps)]

        execution_record.steps_completed = steps

        # 自动标记已完成的任务
        if execution_record.planned_tasks:
            auto_mark_completed_tasks(execution_record)

        # 处理 GIF 录制文件（尊重前端"GIF 录制"开关）
        process_gif_recording(execution_record, enable_gif=enable_gif)

        safe_save(execution_record)

    except Exception as e:
        execution_record.status = 'failed'
        execution_record.end_time = timezone.now()
        execution_record.duration = (execution_record.end_time - execution_record.start_time).total_seconds()
        execution_record.logs += f"\n执行出错: {str(e)}"
        try:
            safe_save(execution_record)
        except Exception as save_error:
            logger.error(f"保存失败状态时出错: {save_error}")
    finally:
        if execution_record.id in stop_signals:
            del stop_signals[execution_record.id]


def start_ai_execution_thread(
    execution_record,
    task_description,
    stop_signals,
    *,
    execution_mode='text',
    enable_gif=True,
):
    """
    创建并启动后台线程执行 AI 任务。

    Args:
        execution_record: AIExecutionRecord 实例
        task_description: 任务描述文本
        stop_signals: 全局 STOP_SIGNALS 字典
        execution_mode: 执行模式
        enable_gif: 是否启用 GIF 录制

    Returns:
        threading.Thread 实例
    """
    thread = threading.Thread(
        target=run_ai_execution_task,
        args=(execution_record, task_description, stop_signals),
        kwargs={
            'execution_mode': execution_mode,
            'enable_gif': enable_gif,
        },
    )
    thread.daemon = True
    thread.start()
    return thread
