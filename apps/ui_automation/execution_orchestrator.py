"""
执行编排器 — 统一的测试执行逻辑。

将 views.py 中 run() 和 run_now() 的 Selenium/Playwright 双分支中
完全相同的步骤数据处理、结果记录、失败处理、截图处理等纯逻辑提取为共享函数。
消除 ~260 行重复代码。
"""

import json
import logging
import traceback

from django.utils import timezone

from .models import TestCaseStep

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 步骤数据准备
# ---------------------------------------------------------------------------

def prepare_steps_data(test_case):
    """从测试用例预提取所有步骤数据，避免在异步上下文中访问 ORM。

    返回不依赖 ORM 的纯数据列表，供 run() 和 run_now() 共用。
    """
    test_steps = list(test_case.steps.all().order_by('step_number'))
    steps_data = []
    for step in test_steps:
        step_data = {
            'step': step,
            'action_type': step.action_type,
            'description': step.description,
            'input_value': step.input_value,
            'key_value': getattr(step, 'key_value', '') or '',
            'wait_time': step.wait_time,
            'assert_type': step.assert_type,
            'assert_value': step.assert_value,
        }
        if step.element:
            step_data['element_data'] = {
                'locator_strategy': step.element.locator_strategy.name if step.element.locator_strategy else 'css',
                'locator_value': step.element.locator_value,
                'name': step.element.name,
                'wait_timeout': step.element.wait_timeout,
                'force_action': step.element.force_action,
                'backup_locators': step.element.backup_locators or [],
            }
        else:
            step_data['element_data'] = None
        steps_data.append(step_data)
    return steps_data


# ---------------------------------------------------------------------------
# 步骤日志构建
# ---------------------------------------------------------------------------

def build_step_start_logs(i, step_count, step_info, action_choices_dict=None):
    """构建单步骤开始的日志条目列表（用于 run() 详细模式）。

    Args:
        i: 当前步骤编号 (1-based)
        step_count: 总步骤数
        step_info: 步骤数据字典，含 step/action_type/description/element_data
        action_choices_dict: ACTION_TYPE_CHOICES 的字典映射

    Returns:
        日志字符串列表
    """
    if action_choices_dict is None:
        action_choices_dict = dict(TestCaseStep.ACTION_TYPE_CHOICES)

    logs = []
    logs.append(f"========== 开始执行步骤 {i}/{step_count} ==========")
    logs.append(f"步骤 {i}/{step_count}:")

    action_type = step_info['action_type']
    description = step_info['description']
    element_data = step_info['element_data']

    action_type_text = action_choices_dict.get(action_type, action_type)
    logs.append(f"  操作: {action_type_text}")

    if description:
        logs.append(f"  说明: {description}")

    if element_data:
        logs.append(f"  元素: {element_data['name']}")
        logs.append(
            f"  定位器: {element_data['locator_strategy']}={element_data['locator_value']}")
    else:
        logs.append("  (此步骤不需要元素)")

    return logs


def build_steps_header_logs(step_count):
    """构建步骤执行区域的头日志。"""
    return [
        "========== 执行测试步骤 ==========",
        f"共有 {step_count} 个步骤需要执行",
        "",
    ]


def build_cleanup_logs():
    """构建资源清理日志。"""
    return [
        "",
        "========== 清理资源 ==========",
    ]


def build_browser_closed_log():
    """浏览器已关闭的日志。"""
    return "✓ 浏览器已关闭"


def build_completion_log(step_count):
    """所有步骤通过时的完成日志。"""
    return f"========== 执行完成 ({step_count} 个步骤全部通过) =========="


def build_no_steps_warning():
    """无步骤警告。"""
    return "警告: 测试用例没有定义任何步骤"


# ---------------------------------------------------------------------------
# 结果记录
# ---------------------------------------------------------------------------

def record_step_result(step_results, i, action_type, description, success, step_log):
    """记录单步骤执行结果到 step_results 列表。"""
    step_results.append({
        'step_number': i,
        'action_type': action_type,
        'description': description or '',
        'success': success,
        'error': None if success else step_log,
    })


# ---------------------------------------------------------------------------
# 失败处理
# ---------------------------------------------------------------------------

def record_step_failure(execution_result, errors, i, step_count, action_type_text,
                        element_data, description, step_log):
    """记录步骤失败：更新 execution_result 并追加 detailed_errors。

    仅用于 run() 详细模式。
    """
    execution_result['status'] = 'failed'
    element_info = element_data['name'] if element_data else "未知元素"
    execution_result['error_message'] = step_log
    if errors is not None:
        errors.append({
            'step_number': i,
            'action_type': action_type_text,
            'element': element_info,
            'message': f"步骤 {i}/{step_count} 执行失败",
            'details': step_log,
            'description': description or '',
        })


def record_step_failure_simple(execution_result, step_log):
    """记录步骤失败（精简版，用于 run_now()）。"""
    execution_result['status'] = 'failed'
    execution_result['error_message'] = step_log


def record_step_exception(step_results, execution_result, errors, i, step_count,
                          action_type_text, element_data, description, exception):
    """记录步骤执行异常：result + detailed_errors。

    仅用于 run() 详细模式。
    """
    tb_str = traceback.format_exc()
    step_results.append({
        'step_number': i,
        'action_type': action_type,
        'description': description or '',
        'success': False,
        'error': str(exception),
    })
    execution_result['status'] = 'failed'
    execution_result['error_message'] = f"步骤 {i} 执行异常: {str(exception)}"

    element_info = element_data['name'] if element_data else "未知元素"
    if errors is not None:
        errors.append({
            'step_number': i,
            'action_type': action_type_text,
            'element': element_info,
            'message': f"步骤 {i}/{step_count} 执行异常",
            'details': f"异常: {str(exception)}\n\n堆栈跟踪:\n{tb_str}",
            'description': description or '',
        })


# ---------------------------------------------------------------------------
# 截图记录
# ---------------------------------------------------------------------------

def add_failure_screenshot(screenshots, screenshot_base64, i, description,
                           action_type_text=None):
    """添加失败截图条目。"""
    if not screenshot_base64:
        return
    desc = description or action_type_text or ''
    screenshots.append({
        'url': screenshot_base64,
        'description': f'步骤 {i} 失败截图: {desc}',
        'step_number': i,
        'timestamp': timezone.now().isoformat(),
    })


def add_manual_screenshot(screenshots, screenshot_base64, i, description):
    """添加手动截图步骤的截图条目。"""
    if not screenshot_base64:
        return
    screenshots.append({
        'url': screenshot_base64,
        'description': f'步骤 {i}: {description or "手动截图"}',
        'step_number': i,
        'timestamp': timezone.now().isoformat(),
    })


def add_exception_screenshot(screenshots, screenshot_base64, i, exception):
    """添加异常截图条目。"""
    if not screenshot_base64:
        return
    screenshots.append({
        'url': screenshot_base64,
        'description': f'步骤 {i} 异常截图: {str(exception)}',
        'step_number': i,
        'timestamp': timezone.now().isoformat(),
    })


# ---------------------------------------------------------------------------
# 引擎工具
# ---------------------------------------------------------------------------

BROWSER_MAP = {
    'chrome': 'chromium',
    'firefox': 'firefox',
    'safari': 'webkit',
}


def resolve_playwright_browser(browser_name):
    """将通用浏览器名映射为 Playwright 内部名称。"""
    return BROWSER_MAP.get(browser_name, 'chromium')


# ---------------------------------------------------------------------------
# 执行结果保存
# ---------------------------------------------------------------------------

def save_execution_result(execution, execution_result, step_results, total_time,
                          screenshots):
    """保存执行结果到 execution 对象并持久化。"""
    execution.status = execution_result['status']
    execution.error_message = execution_result['error_message'] or ''
    execution.execution_logs = json.dumps(step_results, ensure_ascii=False)
    execution.execution_time = total_time
    execution.screenshots = screenshots
    execution.finished_at = timezone.now()
    execution.save()
