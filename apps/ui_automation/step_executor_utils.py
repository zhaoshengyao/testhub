"""
UI 自动化步骤执行共享工具函数

提取 4 个 execute_step 函数中完全重复的纯逻辑：
1. 下拉框/el-select/native-select 检测
2. switchTab 轮询算法
3. 日志和错误信息格式化
4. Select option 值提取

这些是纯函数，无引擎依赖，可用于 Playwright/Selenium 任何版本。
"""
import logging
import re
import time

logger = logging.getLogger(__name__)


# ============================================================
# 元素类型检测（4 个函数中的重复正则逻辑）
# ============================================================

def is_native_select_option(locator_value: str) -> bool:
    """检测定位器是否指向原生 HTML select 的 option 元素"""
    return (
        ('option[' in locator_value or ' > option' in locator_value or '//option' in locator_value) or
        ('select' in locator_value.lower() and 'option' in locator_value.lower())
    )


def is_el_select_trigger(locator_value: str) -> bool:
    """检测定位器是否指向 el-select 容器（下拉框触发器，非选项）

    放宽匹配：只要定位器含 'el-select' 且不含 'el-select-dropdown'（选项）即视为触发器，
    这样框架无关稳定定位链（如 `div.el-select`、`div.el-select:has-text("...")`）也能命中
    特殊通道，点击容器内部的真正触发器 input/.el-select__wrapper。
    """
    lv = locator_value.lower()
    return (
        'el-select' in lv and
        'el-select-dropdown' not in lv
    )


def is_dropdown_option(locator_value: str, locator_strategy: str = '', element_name: str = '') -> bool:
    """检测定位器是否指向下拉框选项（需要特殊点击处理）"""
    return (
        'dropdown' in locator_value.lower() or
        'el-select' in locator_value.lower() or
        '下拉' in element_name or
        '选项' in element_name or
        'role="option"' in locator_value.lower() or
        'el-select-dropdown__item' in locator_value.lower() or
        ('//li' in locator_value and 'span=' in locator_value)  # XPath 下拉框模式
    )


def is_dropdown_option_playwright(locator_value: str, locator_strategy: str = '', element_name: str = '') -> bool:
    """Playwright 版本的下拉框选项检测（更宽松，包括 //li XPath）"""
    if is_dropdown_option(locator_value, locator_strategy, element_name):
        return True
    return (
        (locator_strategy.lower() == 'xpath' and '//li' in locator_value) or
        ('li' in locator_value.lower() and (
            'ul' in locator_value.lower() or 'ol' in locator_value.lower()))
    )


# ============================================================
# Select option 值提取
# ============================================================

def extract_select_option_value(locator_value: str) -> str:
    """从定位器中提取原生 HTML select 的 option value 值"""
    option_value_match = re.search(r'option\[value=["\']([^"\']+)["\']\]', locator_value)
    option_value_xpath_match = re.search(r'option\[@value=["\']([^"\']+)["\']\]', locator_value)

    if option_value_match:
        return option_value_match.group(1)
    elif option_value_xpath_match:
        return option_value_xpath_match.group(1)
    return '1'  # 默认值


def build_select_locator_value(locator_value: str) -> str:
    """从 option 定位器提取纯 select 定位器（去掉 option 部分）"""
    select_value = re.sub(r'\s*>\s*option\[.*?\]', '', locator_value)
    select_value = re.sub(r'\s+option\[.*?\]', '', select_value)
    select_value = re.sub(r'//option\[.*?\]', '', select_value)
    return select_value


def build_select_locator_value_xpath(locator_value: str) -> str:
    """从 XPath option 定位器提取 select 部分"""
    select_match = re.match(r'^(//.*?select)(?:/option)?', locator_value)
    if select_match:
        return select_match.group(1)
    return locator_value.split('/')[0]


# ============================================================
# switchTab 共享算法
# ============================================================

def compute_switch_tab_timeout(wait_time_ms, default: float = 5.0, min_value: float = 5.0) -> float:
    """计算 switchTab 超时时间（秒），确保至少 min_value 秒"""
    if wait_time_ms and wait_time_ms > 0:
        return max(wait_time_ms / 1000, min_value)
    return default


def find_switch_tab_target(pages_or_handles, current,
                           resolved_input_value,
                           start_wait: float, timeout: float,
                           is_polling_func) -> tuple:
    """
    通用的 switchTab 目标查找算法。

    Args:
        pages_or_handles: 获取页面/句柄列表的函数（无参调用返回 list）
        current: 当前页面/句柄
        resolved_input_value: 用户指定的目标（数字索引或 None）
        start_wait: 开始时间
        timeout: 超时时间（秒）
        is_polling_func: 轮询等待函数，接受一个秒数参数

    Returns:
        (target_index, should_switch_found) — target_index=-1 表示使用最新
    """
    target_index = -1

    while True:
        items = pages_or_handles()

        if resolved_input_value and str(resolved_input_value).isdigit():
            idx = int(resolved_input_value)
            if 0 <= idx < len(items):
                return (idx, True)
        else:
            # 自动模式：找非当前页面的
            candidates = [p for p in items if p != current]
            if candidates:
                return (-1, True)
            elif len(items) > 1:
                return (-1, True)

        if time.time() - start_wait > timeout:
            break

        is_polling_func(0.5)

    return (-1, False)


# ============================================================
# 日志格式化（4 个函数中完全重复的字符串拼接）
# ============================================================

def format_click_log_success(element_name: str, locator_strategy: str,
                              locator_value: str, timeout_sec: float,
                              execution_time: float, extra: str = '') -> str:
    """点击操作成功日志"""
    log = f"✓ 点击元素 '{element_name}' 成功\n"
    log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    log += f"  - 超时设置: {timeout_sec}秒\n"
    if extra:
        log += extra
    log += f"  - 执行时间: {execution_time}秒"
    return log


def format_fill_log_success(element_name: str, locator_strategy: str,
                             locator_value: str, input_value: str,
                             original_value: str, timeout_sec: float,
                             execution_time: float,
                             force_action: bool = False,
                             js_fill: bool = False) -> str:
    """输入操作成功日志"""
    method = "使用JavaScript" if js_fill else ""
    log = f"✓ 在元素 '{element_name}' 中输入文本成功{'（' + method + '）' if method else ''}\n"
    log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    if input_value != original_value:
        log += f"  - 变量解析: '{original_value}' => '{input_value}'\n"
    log += f"  - 输入内容: '{input_value}'\n"
    log += f"  - 超时设置: {timeout_sec}秒\n"
    if force_action:
        log += f"  - 强制操作: 是（忽略可见性检查）\n"
    log += f"  - 执行时间: {execution_time}秒"
    return log


def format_get_text_log_success(element_name: str, locator_strategy: str,
                                 locator_value: str, text: str,
                                 timeout_sec: float, execution_time: float) -> str:
    """获取文本成功日志"""
    log = f"✓ 获取元素 '{element_name}' 的文本成功\n"
    log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    log += f"  - 文本内容: '{text}'\n"
    log += f"  - 超时设置: {timeout_sec}秒\n"
    log += f"  - 执行时间: {execution_time}秒"
    return log


def format_assert_success(assert_type: str, value: str,
                           original_value: str = '') -> str:
    """断言成功日志"""
    type_labels = {
        'textContains': '文本包含',
        'textEquals': '文本等于',
        'isVisible': '可见',
        'exists': '存在',
        'urlContains': 'URL包含',
        'urlEquals': 'URL等于',
        'hasAttribute': '具有属性',
    }
    label = type_labels.get(assert_type, assert_type)
    log = f"✓ 断言通过: {label} '{value}'"
    if original_value and value != original_value:
        log += f"\n  - 变量解析: '{original_value}' => '{value}'"
    return log


def format_assert_failure(assert_type: str, value: str,
                           actual: str = '', element_name: str = '',
                           original_value: str = '') -> str:
    """断言失败日志"""
    type_labels = {
        'textContains': '文本不包含',
        'textEquals': '文本不等于',
        'isVisible': '不可见',
        'exists': '不存在',
        'urlContains': 'URL不包含',
        'urlEquals': 'URL不等于',
        'hasAttribute': '不具有属性',
    }
    label = type_labels.get(assert_type, assert_type)
    log = f"✗ 断言失败: {label} '{value}'"
    if original_value and value != original_value:
        log += f"\n  - 变量解析: '{original_value}' => '{value}'"
    if element_name and assert_type in ('isVisible', 'exists'):
        log = f"✗ 断言失败: 元素 '{element_name}' {label}"
    if actual:
        log += f"\n  - 实际: '{actual}'"
    return log


def format_timeout_error(element_name: str, locator_strategy: str,
                          locator_value: str, timeout_sec: float,
                          execution_time: float, error_detail: str = '') -> str:
    """超时错误日志"""
    log = f"✗ 操作超时\n"
    log += f"  - 元素: '{element_name}'\n"
    log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    log += f"  - 超时设置: {timeout_sec}秒\n"
    log += f"  - 实际用时: {execution_time}秒"
    if error_detail:
        log += f"\n  - 错误详情: {error_detail}"
    return log


def format_execution_error(element_name: str, locator_strategy: str,
                            locator_value: str, execution_time: float,
                            error_str: str) -> str:
    """执行失败错误日志"""
    log = f"✗ 执行失败\n"
    log += f"  - 元素: '{element_name}'\n"
    log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    log += f"  - 执行时间: {execution_time}秒\n"
    log += f"  - 错误: {error_str}"
    return log


def format_hover_log_success(element_name: str, locator_strategy: str,
                              locator_value: str, timeout_sec: float,
                              execution_time: float,
                              force_action: bool = False,
                              js_hover: bool = False) -> str:
    """悬停成功日志"""
    method = "使用JavaScript" if js_hover else ""
    log = f"✓ 在元素 '{element_name}' 上悬停成功{'（' + method + '）' if method else ''}\n"
    log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    log += f"  - 超时设置: {timeout_sec}秒\n"
    if force_action:
        log += f"  - 强制操作: 是{'（使用JavaScript悬停）' if js_hover else ''}\n"
    log += f"  - 执行时间: {execution_time}秒"
    return log


def format_key_press_log_success(element_name: str, locator_strategy: str,
                                  locator_value: str, key_value: str,
                                  timeout_sec: float, execution_time: float) -> str:
    """按键成功日志"""
    log = f"✓ 在元素 '{element_name}' 上按键成功\n"
    log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    log += f"  - 按键: {key_value}\n"
    log += f"  - 超时设置: {timeout_sec}秒\n"
    log += f"  - 执行时间: {execution_time}秒"
    return log


# Selenium Keys 名称映射（Playwright 的 key 名 -> Selenium Keys 属性名）
SELENIUM_KEY_MAP = {
    'enter': 'ENTER',
    'return': 'ENTER',
    'escape': 'ESCAPE',
    'esc': 'ESCAPE',
    'tab': 'TAB',
    'backspace': 'BACK_SPACE',
    'delete': 'DELETE',
    'space': 'SPACE',
    'arrowup': 'ARROW_UP',
    'arrowdown': 'ARROW_DOWN',
    'arrowleft': 'ARROW_LEFT',
    'arrowright': 'ARROW_RIGHT',
    'home': 'HOME',
    'end': 'END',
    'pageup': 'PAGE_UP',
    'pagedown': 'PAGE_DOWN',
    'control': 'CONTROL',
    'ctrl': 'CONTROL',
    'alt': 'ALT',
    'shift': 'SHIFT',
    'meta': 'COMMAND',
    'command': 'COMMAND',
}


def normalize_key_value(key_value: str, default: str = 'Enter') -> str:
    """规整按键值，缺省回落到 Enter（录制端只会录白名单按键）。"""
    key = (key_value or '').strip()
    return key or default


def selenium_keys_for(key_value: str):
    """把按键名（可能含 Control+/Shift+ 修饰）转为 Selenium send_keys 可用的序列。

    返回 (keys_sequence, 是否完全解析成功)。未识别的部分按原字符串下发。
    """
    from selenium.webdriver.common.keys import Keys

    parts = [p for p in normalize_key_value(key_value).split('+') if p]
    seq = []
    resolved = True
    for p in parts:
        attr = SELENIUM_KEY_MAP.get(p.lower())
        if attr and hasattr(Keys, attr):
            seq.append(getattr(Keys, attr))
        elif len(p) == 1:
            seq.append(p)
        else:
            resolved = False
            seq.append(p)
    return seq, resolved


def format_scroll_log_success(element_name: str, locator_strategy: str,
                               locator_value: str, timeout_sec: float,
                               execution_time: float) -> str:
    """滚动成功日志"""
    log = f"✓ 滚动到元素 '{element_name}' 成功\n"
    log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    log += f"  - 超时设置: {timeout_sec}秒\n"
    log += f"  - 执行时间: {execution_time}秒"
    return log


def format_wait_for_log_success(element_name: str, locator_strategy: str,
                                 locator_value: str, timeout_sec: float,
                                 execution_time: float) -> str:
    """等待元素出现成功日志"""
    log = f"✓ 等待元素 '{element_name}' 出现成功\n"
    log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    log += f"  - 超时设置: {timeout_sec}秒\n"
    log += f"  - 等待时间: {execution_time}秒"
    return log


def format_wait_log(wait_seconds: float, execution_time: float) -> str:
    """固定等待日志"""
    return f"✓ 固定等待 {wait_seconds} 秒完成 - 耗时 {execution_time}秒"


def format_screenshot_log(execution_time: float) -> str:
    """截图成功日志"""
    log = f"✓ 截图成功\n"
    log += f"  - 截图范围: 整个页面\n"
    log += f"  - 执行时间: {execution_time}秒"
    return log


def format_switch_tab_log(target_index: int, total_pages: int,
                           page_title: str, execution_time: float) -> str:
    """切换标签页成功日志"""
    log = f"✓ 切换标签页成功\n"
    log += f"  - 目标索引: {target_index}/{total_pages - 1}\n"
    log += f"  - 页面标题: {page_title}\n"
    log += f"  - 执行时间: {execution_time}秒"
    return log


def format_select_option_log(element_name: str, select_locator: str,
                              option_value: str, execution_time: float) -> str:
    """Select option 成功日志"""
    log = f"✓ 选择下拉框选项 '{element_name}' 成功\n"
    log += f"  - Select定位器: {select_locator}\n"
    log += f"  - 选中值: {option_value}\n"
    log += f"  - 方法: select_option() (原生HTML select)\n"
    log += f"  - 执行时间: {execution_time}秒"
    return log


def format_dropdown_click_log(element_name: str, locator_strategy: str,
                               locator_value: str, count: int,
                               method_desc: str, auto_close_msg: str,
                               execution_time: float) -> str:
    """下拉框选项点击成功日志"""
    log = f"✓ 点击下拉框选项 '{element_name}' 成功（{method_desc}）\n"
    log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    log += f"  - 匹配数量: {count}\n"
    log += f"  - 执行方法: {method_desc}{auto_close_msg}\n"
    log += f"  - 执行时间: {execution_time}秒"
    return log


def format_dropdown_error_log(element_name: str, locator_strategy: str,
                               locator_value: str, execution_time: float,
                               error: str) -> str:
    """下拉框选项点击失败日志"""
    error_log = f"✗ 点击下拉框选项 '{element_name}' 失败\n"
    error_log += f"  - 定位器: {locator_strategy}={locator_value}\n"
    error_log += f"  - 执行时间: {execution_time}秒\n"
    error_log += f"  - 错误: {error}\n\n"
    error_log += "建议解决方案:\n"
    error_log += "1. 检查元素是否在下拉框展开后才出现在 DOM 中\n"
    error_log += "2. 尝试在点击下拉框后增加等待时间（添加 wait 步骤，等待2000ms）\n"
    error_log += "3. 使用 Playwright get_by_text 定位：文本=无忧行-鸿蒙APP\n"
    error_log += "4. 检查 Vue DevTools 确认组件结构是否与代码匹配"
    return error_log


# ============================================================
# 超时时间计算
# ============================================================

def compute_timeout(element_wait_timeout, step_wait_time,
                    default_ms: int = 5000, for_selenium: bool = False):
    """
    计算统一超时时间。

    Args:
        element_wait_timeout: 元素级超时（秒），None 表示未设置
        step_wait_time: 步骤级等待时间（毫秒）
        default_ms: 默认超时毫秒数
        for_selenium: True 返回秒，False 返回毫秒

    Returns:
        float: 超时时间（秒或毫秒取决于 for_selenium）
    """
    if element_wait_timeout is not None and element_wait_timeout > 0:
        if for_selenium:
            return float(element_wait_timeout)
        return element_wait_timeout * 1000
    elif step_wait_time and step_wait_time > 0:
        if for_selenium:
            return step_wait_time / 1000
        return step_wait_time
    else:
        if for_selenium:
            return default_ms / 1000
        return default_ms
