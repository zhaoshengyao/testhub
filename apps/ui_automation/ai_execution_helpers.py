# -*- coding: utf-8 -*-
"""
AI 执行任务共享辅助函数。

将 AICaseViewSet.run() 和 AIExecutionRecordViewSet.run_adhoc() 中
大量重复的闭包和后处理逻辑收敛到此处，消除约 300 行重复代码。
"""
import logging
import os
import re
import shutil
import threading
import time
from datetime import datetime

from asgiref.sync import sync_to_async
from django.db import connection, DatabaseError
from django.utils import timezone

logger = logging.getLogger(__name__)


def _action_dict(action):
    """把 browser-use 的动作对象统一转成 dict（兼容 pydantic / 旧字典格式）。"""
    try:
        if hasattr(action, 'model_dump'):
            return action.model_dump() or {}
        if hasattr(action, '_action_dict'):
            return action._action_dict or {}
        if hasattr(action, '_dict'):
            return action._dict or {}
        if isinstance(action, dict):
            return action
    except Exception:
        return {}
    return {}


def format_agent_action(action):
    """动作的可读描述；ai_base 的执行日志与步骤落库共用同一实现。"""
    try:
        action_dict = _action_dict(action)
        if not action_dict:
            return "待机"

        descriptions = []
        for name, params in action_dict.items():
            if name == 'mark_task_complete':
                tid = params.get('task_id') if isinstance(params, dict) else params
                descriptions.append(f"✅ 标记任务{tid}完成")
                continue
            if not params and name not in ['scroll_down', 'scroll_up', 'done']:
                continue

            if name in ['go_to_url', 'navigate']:
                url = params.get('url') if isinstance(params, dict) else params
                descriptions.append(f"访问: {url}")
            elif name in ['click_element', 'click']:
                index = params.get('index') if isinstance(params, dict) else params
                descriptions.append(f"点击[{index}]")
            elif name in ['input_text', 'input']:
                text = params.get('text') if isinstance(params, dict) else None
                descriptions.append(f"输入: '{text}'")
            elif name == 'switch_tab':
                descriptions.append(f"切换标签 {params.get('index', params) if isinstance(params, dict) else params}")
            elif name == 'open_new_tab':
                url = params.get('url', params) if isinstance(params, dict) else params
                descriptions.append(f"新标签打开: {url}")
            elif name == 'done':
                text = params.get('text', '') if isinstance(params, dict) else ''
                ok = bool(params.get('success', True)) if isinstance(params, dict) else True
                label = '成功' if ok else '失败'
                descriptions.append(f"🏁 结束[{label}]: {text}" if text else f"🏁 结束[{label}]")
            else:
                descriptions.append(f"{name}")
        return " | ".join(descriptions)
    except Exception:
        return "执行操作"


def history_items(history):
    """
    browser-use 0.10.1 返回 AgentHistoryList，步骤在 `.history` 而不是 `.steps`。
    兼容旧对象（`.steps`）以及可直接迭代的列表。
    """
    if history is None:
        return []
    for attr in ('history', 'steps'):
        items = getattr(history, attr, None)
        if isinstance(items, (list, tuple)):
            return list(items)
    if isinstance(history, (list, tuple)):
        return list(history)
    return []


def inspect_history_signals(history):
    """
    从真实执行历史中提取"成功证据"，不依赖 planned_tasks 的状态（它可能被自动补标污染）。

    Returns:
        dict: explicit_task_ids / done_success / done_seen / step_count
    """
    items = history_items(history)
    explicit_task_ids = set()
    done_success = None
    done_seen = False

    for step in items:
        output = getattr(step, 'model_output', None)
        actions = getattr(output, 'action', None) if output is not None else None
        if actions is None:
            actions = getattr(step, 'action', None)
        if isinstance(actions, dict):
            actions = [actions]
        if not isinstance(actions, (list, tuple)):
            continue

        for action in actions:
            action_dict = _action_dict(action)
            if 'mark_task_complete' in action_dict:
                params = action_dict['mark_task_complete']
                task_id = params.get('task_id') if isinstance(params, dict) else params
                try:
                    explicit_task_ids.add(int(task_id))
                except (TypeError, ValueError):
                    pass
            if 'done' in action_dict:
                done_seen = True
                params = action_dict['done']
                done_success = bool(params.get('success', True)) if isinstance(params, dict) else True

    return {
        'explicit_task_ids': explicit_task_ids,
        'done_success': done_success,
        'done_seen': done_seen,
        'step_count': len(items),
    }


def _count_numbered_substeps(description):
    """统计任务描述里残留的编号子步骤行数（用于识别"合并大任务"）。"""
    return len([line for line in str(description or '').splitlines()
                if re.match(r'^\s*\d+[\.\s、:]+', line.strip())])


def decide_execution_status(planned_tasks, step_count, explicit_task_ids=None, done_success=None, stopped=False):
    """
    收尾状态判定：只有"真实步骤 + 明确完成信号"才能判 passed。

    事故（2026-11-16 id=7）：分析阶段异常兜底成 1 个大任务，第 6 步填项目名时
    auto-mark 把它标 completed，模型从未 done，收尾却按"planned 全完成"判 passed。
    因此这里不再信任 planned_tasks 的 completed 本身，必须核对历史里的
    mark_task_complete / done(success=...) 原始信号。
    """
    if stopped:
        return 'stopped', '任务已由用户停止。'

    planned = planned_tasks or []
    pending = [t for t in planned if t.get('status') != 'completed']
    explicit = set()
    for task_id in (explicit_task_ids or []):
        try:
            explicit.add(int(task_id))
        except (TypeError, ValueError):
            pass

    reasons = []
    if step_count <= 0:
        reasons.append('未产生任何真实执行步骤')

    # 历史脏数据兜底：任务明细如果仍是"1./2./3."合并成的一条大任务，
    # 即使它后来被显式 mark_task_complete，也无法证明每个子步骤真的做完。
    merged = [t for t in planned if _count_numbered_substeps(t.get('description')) >= 2]
    if merged:
        reasons.append(f"{len(merged)} 个任务仍是未拆分的合并大任务，无法逐条核验")

    if planned:
        if pending:
            detail = '；'.join(
                f"#{t.get('id')} {str(t.get('description', ''))[:40]}" for t in pending)
            reasons.append(f"{len(pending)}/{len(planned)} 个规划任务未完成（{detail}）")
        else:
            unconfirmed = [t for t in planned if int(t.get('id', 0) or 0) not in explicit]
            if done_success is False:
                reasons.append('模型已判定任务失败（done success=False）')
            elif unconfirmed and done_success is not True:
                reasons.append(
                    f"{len(unconfirmed)}/{len(planned)} 个任务仅靠自动补标，缺少显式完成确认或成功结束信号")
    else:
        if done_success is False:
            reasons.append('模型已判定任务失败（done success=False）')
        elif done_success is not True:
            reasons.append('既无规划任务，也未收到成功结束信号')

    if reasons:
        return 'failed', '；'.join(reasons) + '，判定为失败。'
    return 'passed', '执行完成：真实步骤与完成信号均已核验。'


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
    【已废弃，保留仅为兼容旧调用】不再把 pending 任务无条件改成 completed。

    2026-11-16 事故：收尾先把所有 pending 补标 completed，再按"planned 全完成"
    判 passed，导致步骤没走完却显示成功。收尾判定已改为
    `decide_execution_status()`（只信真实历史信号），因此这里必须是空操作。
    """
    logger.debug(
        "auto_mark_completed_tasks is deprecated and intentionally a no-op "
        "(execution %s)", getattr(execution_record, 'id', None))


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
    - 执行结果处理（步骤提取、状态判定、GIF 处理）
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

        # 步骤落库：browser-use 的步骤在 AgentHistoryList.history（不是 .steps），
        # 旧代码只查 .steps → 每次 steps_completed 都是空数组，回放看不到执行证据。
        items = history_items(history)
        steps = [extract_step_info(step, i) for i, step in enumerate(items, 1)]
        execution_record.steps_completed = steps

        signals = inspect_history_signals(history)
        stopped = should_stop_sync()
        status, reason = decide_execution_status(
            execution_record.planned_tasks,
            step_count=len(steps),
            explicit_task_ids=signals['explicit_task_ids'],
            done_success=signals['done_success'],
            stopped=stopped,
        )
        execution_record.status = status
        execution_record.logs += f"\n[系统] {reason}"
        if status == 'passed':
            logger.info("✅ Execution %s: %s", execution_record.id, reason)
        else:
            logger.warning("⚠️ Execution %s: %s", execution_record.id, reason)

        execution_record.end_time = timezone.now()
        execution_record.duration = (execution_record.end_time - execution_record.start_time).total_seconds()

        # 有规划任务时保留摘要便于对账；状态判定已完全改用历史信号，
        # 不再在收尾把 pending 补标为 completed。
        if execution_record.planned_tasks:
            total_tasks = len(execution_record.planned_tasks)
            completed_tasks = len(
                [t for t in execution_record.planned_tasks if t.get('status') == 'completed'])
            pending_tasks = len([t for t in execution_record.planned_tasks if t.get('status') == 'pending'])
            logger.info(
                f"🏁 Task completion summary: {completed_tasks}/{total_tasks} tasks completed, {pending_tasks} pending")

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
