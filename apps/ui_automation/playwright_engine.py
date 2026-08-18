"""
Playwright自动化测试执行引擎
用于驱动真实浏览器执行UI自动化测试
"""
import asyncio
import base64
import re
import time
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from playwright.async_api import async_playwright, Page, Browser, BrowserContext, TimeoutError as PlaywrightTimeout
import logging
from apps.core.variable_resolver import resolve_variables
from .step_executor_utils import (
    is_native_select_option, is_dropdown_option, is_el_select_trigger,
    extract_select_option_value, build_select_locator_value,
    build_select_locator_value_xpath, compute_timeout,
    format_click_log_success, format_fill_log_success, format_get_text_log_success,
    format_hover_log_success, format_scroll_log_success, format_wait_for_log_success,
    format_wait_log, format_screenshot_log, format_switch_tab_log,
    format_select_option_log, format_dropdown_click_log, format_dropdown_error_log,
    format_assert_success, format_assert_failure, format_timeout_error, format_execution_error,
    compute_switch_tab_timeout, format_key_press_log_success, normalize_key_value,
)

logger = logging.getLogger(__name__)

class PlaywrightTestEngine:
    """Playwright测试执行引擎"""

    def __init__(self, browser_type='chromium', headless=True):
        """
        初始化测试引擎

        Args:
            browser_type: 浏览器类型 (chromium, firefox, webkit)
            headless: 是否无头模式
        """
        self.browser_type = browser_type
        self.headless = headless
        self.playwright = None
        self.browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None

    async def start(self):
        """启动浏览器"""
        try:
            self.playwright = await async_playwright().start()

            # 根据浏览器类型选择启动方式
            if self.browser_type == 'chromium':
                browser_launcher = self.playwright.chromium
            elif self.browser_type == 'firefox':
                browser_launcher = self.playwright.firefox
            elif self.browser_type == 'webkit':
                browser_launcher = self.playwright.webkit
            else:
                browser_launcher = self.playwright.chromium

            # 启动浏览器
            self.browser = await browser_launcher.launch(
                headless=self.headless,
                args=['--disable-blink-features=AutomationControlled']  # 避免被检测
            )

            # 创建浏览器上下文
            self.context = await self.browser.new_context(
                viewport={'width': 1920, 'height': 1080},
                user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36',
                ignore_https_errors=True  # 忽略HTTPS证书错误
            )

            # 创建页面
            self.page = await self.context.new_page()

            logger.info(f"浏览器启动成功: {self.browser_type}, headless={self.headless}")

        except Exception as e:
            logger.error(f"启动浏览器失败: {str(e)}")
            raise

    async def stop(self):
        """关闭浏览器"""
        try:
            if self.page:
                await self.page.close()
            if self.context:
                await self.context.close()
            if self.browser:
                await self.browser.close()
            if self.playwright:
                await self.playwright.stop()
            logger.info("浏览器已关闭")
        except Exception as e:
            logger.error(f"关闭浏览器失败: {str(e)}")

    def _simple_locator(self, page, strategy, value):
        """构造一个朴素定位器，用于计数/候选解析（不做下拉/select 特殊包装）。"""
        s = (strategy or 'css').lower()
        if s == 'id':
            return page.locator(f'#{value}')
        if s in ('css', 'css selector'):
            return page.locator(value)
        if s == 'xpath':
            return page.locator(f'xpath={value}')
        if s == 'text':
            return page.get_by_text(value)
        if s == 'name':
            return page.locator(f'[name="{value}"]')
        if s == 'placeholder':
            return page.get_by_placeholder(value)
        if s == 'role':
            return page.get_by_role(value)
        if s == 'label':
            return page.get_by_label(value)
        if s == 'title':
            return page.get_by_title(value)
        if s == 'test-id':
            return page.get_by_test_id(value)
        return page.locator(value)

    async def _resolve_candidate(self, page, strategy, value, backups):
        """按候选定位链解析最佳定位器，返回 (strategy, value)。

        注意：异步 Playwright 的 Locator.count() 是协程，必须 await，
        否则计数恒为协程对象、回退逻辑失效（历史 bug）。
        """
        from .locator_candidates import choose_locator_async

        async def count_fn(s, v):
            try:
                return await self._simple_locator(page, s, v).count()
            except Exception:
                return 0

        return await choose_locator_async(strategy, value, backups, count_fn)

    async def _candidate_diagnosis(self, element_data, resolved_strategy, resolved_value):
        """失败时输出每个候选定位器的实时匹配数，便于定位为什么找不到元素。"""
        try:
            backups = element_data.get('backup_locators') or []
            primary = (element_data.get('locator_strategy', 'css'),
                       element_data.get('locator_value', ''))
            chain = [{'strategy': primary[0], 'value': primary[1]}] + list(backups)
            seen = set()
            lines = []
            for c in chain:
                s = (c.get('strategy') or 'css')
                v = c.get('value')
                if not v or (s.lower(), v) in seen:
                    continue
                seen.add((s.lower(), v))
                try:
                    n = await self._simple_locator(self.page, s, v).count()
                except Exception:
                    n = -1
                tag = '  <-- 本次选用' if (
                    s.lower() == (resolved_strategy or '').lower() and v == resolved_value
                ) else ''
                lines.append(f'    - {s}={v!r} => {n} 个匹配{tag}')
            if lines:
                return '\n候选定位诊断:\n' + '\n'.join(lines)
        except Exception:
            pass
        return ''

    async def execute_step(self, step, element_data: Dict) -> Tuple[bool, str, Optional[str]]:
        """
        执行单个测试步骤

        Args:
            step: 测试步骤对象
            element_data: 元素数据字典 {locator_strategy, locator_value, name}

        Returns:
            (是否成功, 日志信息, 截图base64)
        """
        action_type = step.action_type
        
        # 预先解析变量
        resolved_input_value = step.input_value
        if step.input_value:
            resolved_input_value = resolve_variables(step.input_value)
            
        resolved_assert_value = step.assert_value
        if step.assert_value:
            resolved_assert_value = resolve_variables(step.assert_value)
            
        start_time = time.time()
        screenshot_base64 = None

        try:
            # wait和screenshot操作不需要元素定位器
            if action_type == 'wait':
                wait_seconds = step.wait_time / 1000 if step.wait_time else 1
                await asyncio.sleep(wait_seconds)
                execution_time = round(time.time() - start_time, 2)
                return True, format_wait_log(wait_seconds, execution_time), None

            elif action_type == 'screenshot':
                screenshot = await self.page.screenshot()
                screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                execution_time = round(time.time() - start_time, 2)
                return True, format_screenshot_log(execution_time), screenshot_base64

            elif action_type == 'switchTab':
                # 切换标签页
                timeout = compute_switch_tab_timeout(step.wait_time)

                start_wait = time.time()
                current_page = self.page
                target_index = -1

                while True:
                    pages = self.context.pages
                    target_index = -1
                    should_switch = False

                    if resolved_input_value and str(resolved_input_value).isdigit():
                        idx = int(resolved_input_value)
                        if 0 <= idx < len(pages):
                            target_index = idx
                            should_switch = True
                    else:
                        target_index = -1
                        if pages[-1] != current_page:
                            should_switch = True
                        elif len(pages) == 1 and pages[0] == current_page:
                            should_switch = False
                        else:
                            should_switch = False

                    if should_switch:
                        break

                    if time.time() - start_wait > timeout:
                        break

                    await asyncio.sleep(0.5)

                pages = self.context.pages
                if target_index == -1:
                    target_page = pages[-1]
                    final_target_index = len(pages) - 1
                else:
                    target_page = pages[target_index]
                    final_target_index = target_index

                await target_page.bring_to_front()
                self.page = target_page

                execution_time = round(time.time() - start_time, 2)
                title = await self.page.title()
                return True, format_switch_tab_log(final_target_index, len(pages), title, execution_time), None

            # 其他操作需要元素定位器
            # 获取元素定位器
            locator_strategy = element_data.get('locator_strategy', 'css')
            locator_value = element_data.get('locator_value', '')
            element_name = element_data.get('name', '未知元素')

            # 候选定位链回退：主定位器未精确命中时，依次尝试 backup_locators
            backups = element_data.get('backup_locators') or []
            if backups:
                try:
                    locator_strategy, locator_value = await self._resolve_candidate(
                        self.page, locator_strategy, locator_value, backups)
                except Exception:
                    pass

            # 获取强制操作选项（用于visibility:hidden的元素）
            force_action = element_data.get('force_action', False)

            # 计算超时时间
            timeout_ms = compute_timeout(element_data.get('wait_timeout'), step.wait_time)

            # 根据定位策略获取元素
            if locator_strategy.lower() == 'id':
                locator = self.page.locator(f'#{locator_value}')
            elif locator_strategy.lower() in ['css', 'css selector']:
                # CSS 定位器，对于可能匹配多个元素的情况，添加 .first
                # 特别是下拉框选项，可能有多个同名选项
                if any(keyword in locator_value.lower() for keyword in ['dropdown', 'el-select', ':has(', 'li']):
                    # 如果是下拉框选项，强制只查找可见元素
                    if 'visible=true' not in locator_value:
                        locator = self.page.locator(f"{locator_value} >> visible=true").first
                    else:
                        locator = self.page.locator(locator_value).first
                else:
                    locator = self.page.locator(locator_value)
            elif locator_strategy.lower() == 'xpath':
                # XPath 定位器
                # 如果是下拉框选项，强制只查找可见元素
                if any(keyword in locator_value.lower() for keyword in ['dropdown', 'el-select', ':has(', 'li']):
                    if 'visible=true' not in locator_value:
                        locator = self.page.locator(f"xpath={locator_value} >> visible=true").first
                    else:
                        locator = self.page.locator(f"xpath={locator_value}").first
                # 如果 XPath 已经包含索引 [n]，不要添加 .first（会冲突）
                elif '[' in locator_value and ']' in locator_value:
                    locator = self.page.locator(f'xpath={locator_value}')
                else:
                    # 如果没有索引，添加 .first 避免 strict mode violation
                    locator = self.page.locator(f'xpath={locator_value}').first
            elif locator_strategy.lower() == 'text':
                # 文本定位器可能同时命中容器与子节点（如 EP 按钮里的 <span>），
                # 取 .first 点中最内层可点击元素，避免 strict-mode 冲突
                locator = self.page.get_by_text(locator_value).first
            elif locator_strategy.lower() == 'name':
                locator = self.page.locator(f'[name="{locator_value}"]')
            elif locator_strategy.lower() == 'placeholder':
                locator = self.page.get_by_placeholder(locator_value)
            elif locator_strategy.lower() == 'role':
                locator = self.page.get_by_role(locator_value)
            elif locator_strategy.lower() == 'label':
                locator = self.page.get_by_label(locator_value)
            elif locator_strategy.lower() == 'title':
                locator = self.page.get_by_title(locator_value)
            elif locator_strategy.lower() == 'test-id':
                locator = self.page.get_by_test_id(locator_value)
            else:
                # 默认使用CSS选择器
                locator = self.page.locator(locator_value)

            # 执行操作
            execution_time = 0

            if action_type == 'click':
                # 检测是否是原生HTML select的option元素（优先检测）
                is_native_sel = is_native_select_option(locator_value)

                if is_native_sel:
                    logger.info(f"检测到原生HTML select元素，使用select_option方法...")

                    option_value = extract_select_option_value(locator_value)
                    select_locator_value = build_select_locator_value(locator_value)

                    logger.info(f"Select定位器: {select_locator_value}, Option值: {option_value}")

                    try:
                        if locator_strategy.lower() == 'xpath':
                            select_locator_value = build_select_locator_value_xpath(locator_value)
                            select_locator = self.page.locator(f"xpath={select_locator_value}")
                        else:
                            select_locator = self.page.locator(select_locator_value)

                        await select_locator.select_option(value=option_value, timeout=timeout_ms)

                        execution_time = round(time.time() - start_time, 2)
                        return True, format_select_option_log(
                            element_name, select_locator_value, option_value, execution_time), None

                    except Exception as e:
                        logger.error(f"select_option失败: {e}")
                        pass

                # 对于下拉框选项，需要特殊处理
                is_dropdown = is_dropdown_option(locator_value, element_name=element_name)
                is_select_trig = is_el_select_trigger(locator_value)

                if is_select_trig:
                    # el-select 容器：点击内部的真正触发器，触发完整事件链
                    logger.info(f"检测到 el-select 容器，使用 Playwright 原生点击...")
                    try:
                        # 等待容器出现
                        await locator.wait_for(state='visible', timeout=timeout_ms)
                        # 点击内部的 wrapper 或 input（使用 Playwright 原生点击，会触发完整事件）
                        wrapper_locator = locator.locator('.el-select__wrapper, input').first
                        await wrapper_locator.click(timeout=timeout_ms, no_wait_after=False)
                        # 等待下拉框展开动画
                        await asyncio.sleep(0.5)
                        
                        execution_time = round(time.time() - start_time, 2)
                        return True, format_click_log_success(
                            element_name, locator_strategy, locator_value,
                            timeout_ms / 1000, execution_time,
                            extra=f"  - 特殊处理: Playwright原生点击内部触发器 + 等待展开\n"), None
                    except Exception as e:
                        logger.warning(f"Playwright 点击失败，尝试其他方法: {e}")
                        
                        # 备用方案：使用完整的事件链
                        try:
                            await locator.locator('.el-select__wrapper, input').first.evaluate("""
                                element => {
                                    const events = [
                                        new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }),
                                        new MouseEvent('mouseup', { bubbles: true, cancelable: true, view: window }),
                                        new MouseEvent('click', { bubbles: true, cancelable: true, view: window })
                                    ];
                                    events.forEach(event => element.dispatchEvent(event));
                                }
                            """)
                            await asyncio.sleep(0.5)
                            execution_time = round(time.time() - start_time, 2)
                            return True, format_click_log_success(
                                element_name, locator_strategy, locator_value,
                                timeout_ms / 1000, execution_time,
                                extra=f"  - 特殊处理: 事件链 fallback\n"), None
                        except Exception as e2:
                            logger.error(f"所有点击方法都失败: {e2}")
                            raise
                
                elif is_dropdown:
                    # 下拉框选项：需要特殊处理，确保能正确触发 Vue/Element Plus 的 v-model 更新
                    logger.info(f"检测到下拉框选项，使用 Playwright + Vue 数据更新策略...")
                    
                    # 等待下拉框完全展开并渲染
                    await asyncio.sleep(0.8)
                    
                    try:
                        # 等待元素在 DOM 中（不要求可见）
                        await locator.wait_for(state='attached', timeout=timeout_ms)
                        logger.info(f"元素已在 DOM 中，执行 Vue 数据更新...")
                        
                        # 策略：直接通过 page.evaluate() 操作，绕过 locator 的 actionability 检查
                        # locator.evaluate() 会等待元素可见，但下拉框选项可能是隐藏的
                        # 所以我们使用 page.evaluate() 并传递定位器表达式
                        
                        # 根据定位策略构造 JavaScript 选择器
                        if locator_strategy.lower() == 'xpath':
                            js_selector_code = f"""
                                const xpath = {repr(locator_value)};
                                const result = document.evaluate(xpath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
                                let element = null;
                                for (let i = 0; i < result.snapshotLength; i++) {{
                                    const node = result.snapshotItem(i);
                                    // 检查可见性: offsetParent 不为 null (且不是 fixed 定位) 或者 getComputedStyle display != none
                                    if (node.offsetParent !== null || window.getComputedStyle(node).display !== 'none') {{
                                        element = node;
                                        break;
                                    }}
                                }}
                            """
                        elif locator_strategy.lower() == 'css selector':
                            js_selector_code = f"""
                                const elements = document.querySelectorAll({repr(locator_value)});
                                let element = null;
                                for (const el of elements) {{
                                    if (el.offsetParent !== null || window.getComputedStyle(el).display !== 'none') {{
                                        element = el;
                                        break;
                                    }}
                                }}
                            """
                        else:
                            # 其他策略：尝试作为 CSS 选择器
                            js_selector_code = f"""
                                const elements = document.querySelectorAll({repr(locator_value)});
                                let element = null;
                                for (const el of elements) {{
                                    if (el.offsetParent !== null || window.getComputedStyle(el).display !== 'none') {{
                                        element = el;
                                        break;
                                    }}
                                }}
                            """
                        
                        # 构造基础定位器（不带 visible=true，因为我们要手动遍历）
                        base_locator_value = locator_value.replace(' >> visible=true', '')
                        
                        if locator_strategy.lower() == 'xpath':
                            if not base_locator_value.startswith('xpath='):
                                candidates = self.page.locator(f"xpath={base_locator_value}")
                            else:
                                candidates = self.page.locator(base_locator_value)
                        elif locator_strategy.lower() == 'css selector':
                            candidates = self.page.locator(base_locator_value)
                        else:
                            # 其他策略暂按 CSS 处理
                            candidates = self.page.locator(base_locator_value)
                        
                        # 获取匹配元素数量
                        count = await candidates.count()
                        logger.info(f"找到 {count} 个匹配元素，开始寻找可见元素...")
                        
                        found_visible = False
                        for i in range(count):
                            candidate = candidates.nth(i)
                            if await candidate.is_visible():
                                logger.info(f"找到第 {i+1} 个元素是可见的，执行点击...")
                                try:
                                    await candidate.click(timeout=timeout_ms)
                                    found_visible = True
                                    method_desc = f"iterative-click(index={i})"
                                    break
                                except Exception as e:
                                    logger.warning(f"点击第 {i+1} 个元素失败: {e}")
                        
                        if not found_visible:
                            logger.warning("未找到可见的下拉框选项元素，尝试点击第一个...")
                            try:
                                await candidates.first.click(force=True, timeout=timeout_ms)
                                method_desc = "fallback-force-click"
                            except Exception as e:
                                logger.error(f"强制点击失败: {e}")
                                raise e

                        # 检查并关闭多选下拉框
                        try:
                            await asyncio.sleep(0.5)
                            dropdown = self.page.locator('.el-select-dropdown').first
                            if await dropdown.is_visible():
                                logger.info(f"多选下拉框未自动关闭，点击空白处关闭...")
                                await self.page.click('body', position={'x': 10, 'y': 10}, timeout=3000)
                                auto_close_msg = " + 自动关闭"
                            else:
                                auto_close_msg = ""
                        except Exception as exc:
                            logger.debug("自动关闭多选下拉框失败（忽略）: %s", exc)
                            auto_close_msg = ""
                        
                        execution_time = round(time.time() - start_time, 2)
                        return True, format_dropdown_click_log(
                            element_name, locator_strategy, base_locator_value,
                            count, method_desc, auto_close_msg, execution_time), None
                        
                        logger.info(f"JS执行结果: {js_result}")
                        
                        # 等待 Vue 响应式更新完成
                        await asyncio.sleep(0.8)
                        
                        # 检查并关闭多选下拉框
                        try:
                            dropdown = self.page.locator('.el-select-dropdown').first
                            if await dropdown.is_visible():
                                logger.info(f"多选下拉框未自动关闭，点击空白处关闭...")
                                await self.page.click('body', position={'x': 10, 'y': 10}, timeout=3000)
                                await asyncio.sleep(0.5)
                                auto_close_msg = " + 自动关闭"
                            else:
                                auto_close_msg = ""
                        except Exception as exc:
                            logger.debug("自动关闭多选下拉框失败（忽略）: %s", exc)
                            auto_close_msg = ""
                        
                        execution_time = round(time.time() - start_time, 2)
                        method_desc = js_result.get('method', 'unknown') if isinstance(js_result, dict) else 'unknown'
                        log = f"✓ 点击下拉框选项 '{element_name}' 成功（{method_desc})\n"
                        log += f"  - 定位器: {locator_strategy}={locator_value}\n"
                        log += f"  - 超时设置: {timeout_ms/1000}秒\n"
                        log += f"  - 更新方法: {method_desc}{auto_close_msg}\n"
                        if isinstance(js_result, dict) and 'allValues' in js_result:
                            log += f"  - 当前选中值: {js_result['allValues']}\n"
                        log += f"  - 执行时间: {execution_time}秒"
                        return True, log, None
                    except Exception as e:
                        logger.error(f"下拉框选项点击失败: {e}")
                        execution_time = round(time.time() - start_time, 2)

                        error_log = format_dropdown_error_log(
                            element_name, locator_strategy, locator_value, execution_time, str(e))

                        # 尝试捕获截图
                        screenshot_base64 = None
                        try:
                            screenshot = await self.page.screenshot()
                            screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        except Exception as e:
                            logger.warning(f"Failed to capture error screenshot: {e}")

                        # 返回: (是否成功, 日志信息, 截图base64)
                        return False, error_log, screenshot_base64
                else:
                    # 普通元素：正常点击
                    # 如果启用了强制操作，先等待元素在 DOM 中，不要求可见
                    if force_action:
                        try:
                            await locator.wait_for(state='attached', timeout=timeout_ms)
                        except Exception as e:
                            logger.warning(f"Element wait_for attached fallback: {e}")
                    
                    await locator.click(timeout=timeout_ms, force=force_action)
                    execution_time = round(time.time() - start_time, 2)
                    return True, format_click_log_success(
                        element_name, locator_strategy, locator_value,
                        timeout_ms / 1000, execution_time,
                        extra=f"  - 强制操作: 是（跳过可见性检查，等待attached）\n" if force_action else ""), None

            elif action_type == 'fill':
                await locator.fill(resolved_input_value, timeout=timeout_ms, force=force_action)
                execution_time = round(time.time() - start_time, 2)
                await asyncio.sleep(0.3)
                return True, format_fill_log_success(
                    element_name, locator_strategy, locator_value,
                    resolved_input_value, step.input_value,
                    timeout_ms / 1000, execution_time, force_action=force_action), None

            elif action_type == 'keyPress':
                key_value = normalize_key_value(getattr(step, 'key_value', ''))
                await locator.press(key_value, timeout=timeout_ms)
                execution_time = round(time.time() - start_time, 2)
                await asyncio.sleep(0.3)
                return True, format_key_press_log_success(
                    element_name, locator_strategy, locator_value,
                    key_value, timeout_ms / 1000, execution_time), None

            elif action_type == 'getText':
                text = await locator.inner_text(timeout=timeout_ms)
                execution_time = round(time.time() - start_time, 2)
                return True, format_get_text_log_success(
                    element_name, locator_strategy, locator_value,
                    text, timeout_ms / 1000, execution_time), None

            elif action_type == 'waitFor':
                await locator.wait_for(state='visible', timeout=timeout_ms)
                execution_time = round(time.time() - start_time, 2)
                return True, format_wait_for_log_success(
                    element_name, locator_strategy, locator_value,
                    timeout_ms / 1000, execution_time), None

            elif action_type == 'hover':
                await locator.hover(timeout=timeout_ms, force=force_action)
                execution_time = round(time.time() - start_time, 2)
                return True, format_hover_log_success(
                    element_name, locator_strategy, locator_value,
                    timeout_ms / 1000, execution_time, force_action=force_action), None

            elif action_type == 'scroll':
                await locator.scroll_into_view_if_needed(timeout=timeout_ms)
                execution_time = round(time.time() - start_time, 2)
                return True, format_scroll_log_success(
                    element_name, locator_strategy, locator_value,
                    timeout_ms / 1000, execution_time), None

            elif action_type == 'assert':
                if step.assert_type == 'textContains':
                    text = await locator.inner_text(timeout=timeout_ms)
                    if resolved_assert_value in text:
                        return True, format_assert_success('textContains', resolved_assert_value, step.assert_value), None
                    else:
                        log = format_assert_failure('textContains', resolved_assert_value, text, original_value=step.assert_value)
                        screenshot = await self.page.screenshot()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'textEquals':
                    text = await locator.inner_text(timeout=timeout_ms)
                    if text == resolved_assert_value:
                        return True, format_assert_success('textEquals', resolved_assert_value, step.assert_value), None
                    else:
                        log = format_assert_failure('textEquals', resolved_assert_value, text, original_value=step.assert_value)
                        screenshot = await self.page.screenshot()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'isVisible':
                    is_visible = await locator.is_visible()
                    if is_visible:
                        return True, f"✓ 断言通过: 元素 '{element_name}' 可见", None
                    else:
                        log = format_assert_failure('isVisible', element_name, element_name=element_name)
                        screenshot = await self.page.screenshot()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'exists':
                    count = await locator.count()
                    if count > 0:
                        return True, f"✓ 断言通过: 元素 '{element_name}' 存在", None
                    else:
                        log = format_assert_failure('exists', element_name, element_name=element_name)
                        screenshot = await self.page.screenshot()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'urlContains':
                    current_url = self.page.url
                    if resolved_assert_value in current_url:
                        return True, format_assert_success('urlContains', resolved_assert_value, step.assert_value), None
                    else:
                        log = format_assert_failure('urlContains', resolved_assert_value, current_url, original_value=step.assert_value)
                        screenshot = await self.page.screenshot()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'urlEquals':
                    current_url = self.page.url
                    if current_url == resolved_assert_value:
                        return True, format_assert_success('urlEquals', resolved_assert_value, step.assert_value), None
                    else:
                        log = format_assert_failure('urlEquals', resolved_assert_value, current_url, original_value=step.assert_value)
                        screenshot = await self.page.screenshot()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'hasAttribute':
                    attr_name = resolved_assert_value
                    attr_value = step.assert_expected or ''
                    actual_value = await locator.get_attribute(attr_name, timeout=timeout_ms)
                    if attr_value:
                        if actual_value == attr_value:
                            return True, f"✓ 断言通过: 元素 '{element_name}' 属性 '{attr_name}' 值为 '{attr_value}'", None
                        else:
                            log = f"✗ 断言失败: 元素 '{element_name}' 属性 '{attr_name}' 期望值 '{attr_value}'，实际值 '{actual_value}'"
                            screenshot = await self.page.screenshot()
                            screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                            return False, log, screenshot_base64
                    else:
                        if actual_value is not None:
                            return True, f"✓ 断言通过: 元素 '{element_name}' 具有属性 '{attr_name}'", None
                        else:
                            log = f"✗ 断言失败: 元素 '{element_name}' 不具有属性 '{attr_name}'"
                            screenshot = await self.page.screenshot()
                            screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                            return False, log, screenshot_base64


            else:
                log = f"⚠ 未知的操作类型: {action_type}"
                return True, log, None

        except PlaywrightTimeout as e:
            execution_time = round(time.time() - start_time, 2)
            log = format_timeout_error(element_name, locator_strategy, locator_value,
                                        timeout_ms / 1000, execution_time, str(e))
            log += await self._candidate_diagnosis(element_data, locator_strategy, locator_value)
            try:
                screenshot = await self.page.screenshot()
                screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
            except Exception as e2:
                logger.warning("Failed to capture timeout screenshot: %s", e2)
            return False, log, screenshot_base64

        except Exception as e:
            execution_time = round(time.time() - start_time, 2)
            log = format_execution_error(element_name, locator_strategy, locator_value,
                                          execution_time, str(e))
            log += await self._candidate_diagnosis(element_data, locator_strategy, locator_value)
            try:
                screenshot = await self.page.screenshot()
                screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
            except Exception as e2:
                logger.warning("Failed to capture error screenshot: %s", e2)
            return False, log, screenshot_base64

    async def navigate(self, url: str) -> Tuple[bool, str]:
        """
        导航到指定URL

        Args:
            url: 目标URL

        Returns:
            (是否成功, 日志信息)
        """
        try:
            # 检测是否在Linux服务器环境
            import platform
            is_linux = platform.system() == 'Linux'

            # 使用 networkidle 等待页面加载完成
            await self.page.goto(url, wait_until='networkidle', timeout=30000)

            # 额外等待，确保动态内容加载（Vue/React等SPA应用）
            # 服务器无头模式需要更长的等待时间
            extra_wait = 3 if is_linux else 2
            await asyncio.sleep(extra_wait)

            log = f"✓ 成功导航到: {url}\n"
            log += f"  - 等待页面加载完成（networkidle + 额外{extra_wait}秒）"
            return True, log
        except Exception as e:
            log = f"✗ 导航失败: {url}\n  - 错误: {str(e)}"
            return False, log

    async def capture_screenshot(self) -> str:
        """
        捕获当前页面截图

        Returns:
            截图的base64字符串
        """
        try:
            screenshot = await self.page.screenshot(full_page=True)
            return f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
        except Exception as e:
            logger.error(f"捕获截图失败: {str(e)}")
            return None
