"""
Selenium自动化测试执行引擎
用于驱动真实浏览器执行UI自动化测试
"""
import base64
import time
from apps.core.variable_resolver import resolve_variables
from .step_executor_utils import (
    is_dropdown_option, is_el_select_trigger, compute_timeout,
    format_click_log_success, format_fill_log_success, format_get_text_log_success,
    format_hover_log_success, format_scroll_log_success, format_wait_for_log_success,
    format_wait_log, format_screenshot_log, format_switch_tab_log,
    format_assert_success, format_assert_failure, format_timeout_error, format_execution_error,
    compute_switch_tab_timeout, format_key_press_log_success, normalize_key_value,
    selenium_keys_for,
)
import os
import shutil
import traceback
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.action_chains import ActionChains
from selenium.common.exceptions import TimeoutException, NoSuchElementException, ElementNotInteractableException
import logging

logger = logging.getLogger(__name__)


class SeleniumTestEngine:
    """Selenium测试执行引擎"""

    def __init__(self, browser_type='chrome', headless=True,
                 enable_self_heal=None, max_self_heal=None, heal_config=None):
        """
        初始化测试引擎

        Args:
            browser_type: 浏览器类型 (chrome, firefox, safari, edge)
            headless: 是否无头模式
            enable_self_heal: 是否启用动态自愈定位（元素彻底改版/消失时的 LLM 兜底）；
                             默认 None → 从配置中心「UI 自愈定位配置」读取
            max_self_heal: 每用例自愈次数上限（节流，防止掩盖真 bug）；默认 None → 同上读取
            heal_config: AIModelConfig 实例；为 None 则即便开启也不自愈
        """
        self.browser_type = browser_type
        self.headless = headless
        self.driver = None
        # 动态自愈定位（P0）：候选定位链全失败时交由 LLM 兜底重定位
        # 默认 None → 从配置中心「UI 自愈定位配置」读取（B2 修订）
        if enable_self_heal is None or max_self_heal is None:
            try:
                from apps.requirement_analysis.models import UiSelfHealConfig
                _eff = UiSelfHealConfig.get_effective()
                if enable_self_heal is None:
                    enable_self_heal = _eff.enable_self_heal
                if max_self_heal is None:
                    max_self_heal = _eff.max_self_heal_per_case
            except Exception as e:
                logger.warning(f"⚠️ 读取自愈全局配置失败，使用默认: {e}")
                if enable_self_heal is None:
                    enable_self_heal = True
                if max_self_heal is None:
                    max_self_heal = 3
        self.enable_self_heal = enable_self_heal
        self.max_self_heal = max_self_heal
        self.heal_config = heal_config
        self._self_heal_count = 0  # 自愈成功计数（兼作节流计数）
        self._self_heal_attempts = 0  # D3 观测：自愈触发（含失败）累计数

    @staticmethod
    def check_browser_available(browser_type='chrome'):
        """
        检查浏览器是否可用

        Args:
            browser_type: 浏览器类型

        Returns:
            (是否可用, 错误信息)
        """
        try:
            if browser_type == 'chrome':
                # 检查 Chrome 浏览器是否安装
                chrome_paths = [
                    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',  # macOS
                    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',  # Windows
                    'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',  # Windows 32-bit
                    '/usr/bin/google-chrome',  # Linux
                    '/usr/bin/chromium-browser',  # Linux (Chromium)
                ]
                if not any(os.path.exists(path) for path in chrome_paths):
                    return False, "Chrome 浏览器未安装。请先安装 Google Chrome 浏览器。"
                return True, None

            elif browser_type == 'firefox':
                # 检查 Firefox 浏览器是否安装
                firefox_paths = [
                    '/Applications/Firefox.app/Contents/MacOS/firefox',  # macOS
                    'C:\\Program Files\\Mozilla Firefox\\firefox.exe',  # Windows
                    'C:\\Program Files (x86)\\Mozilla Firefox\\firefox.exe',  # Windows 32-bit
                    '/usr/bin/firefox',  # Linux
                ]
                if not any(os.path.exists(path) for path in firefox_paths):
                    return False, "Firefox 浏览器未安装。请先安装 Mozilla Firefox 浏览器。"
                return True, None

            elif browser_type == 'edge':
                # 检查 Edge 浏览器是否安装
                edge_paths = [
                    '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',  # macOS
                    'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',  # Windows
                    'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',  # Windows
                ]
                if not any(os.path.exists(path) for path in edge_paths):
                    return False, "Edge 浏览器未安装。请先安装 Microsoft Edge 浏览器。"
                return True, None

            elif browser_type == 'safari':
                # Safari 只在 macOS 上可用
                import platform
                if platform.system() != 'Darwin':
                    return False, "Safari 浏览器不可用。Safari 仅在 macOS 系统上可用。"

                # 检查 safaridriver 是否存在
                safaridriver_path = '/usr/bin/safaridriver'
                if not os.path.exists(safaridriver_path):
                    return False, "Safari WebDriver 不可用。请在终端执行: sudo safaridriver --enable"

                # Safari 需要手动启用远程自动化
                # 这个只能在实际启动时检查，这里给出提示
                return True, "请确保已在 Safari 设置 -> 高级 -> 显示开发菜单中启用，并在开发菜单中勾选'允许远程自动化'"

            else:
                return True, None  # 未知浏览器类型，跳过检查

        except Exception as e:
            logger.error(f"检查浏览器可用性时出错: {str(e)}")
            return True, None  # 检查出错时跳过，让实际启动时处理

    def start(self):
        """启动浏览器"""
        try:
            # 配置webdriver_manager使用本地缓存，避免每次下载
            os.environ['WDM_LOG_LEVEL'] = '0'  # 减少日志输出
            os.environ['WDM_PRINT_FIRST_LINE'] = 'False'  # 不打印首行信息
            
            # 先检查浏览器是否可用
            is_available, error_msg = self.check_browser_available(self.browser_type)
            if not is_available:
                logger.error(f"浏览器不可用: {error_msg}")
                # 提供安装建议
                install_tips = {
                    'chrome': 'brew install --cask google-chrome',
                    'firefox': 'brew install --cask firefox',
                    'edge': 'brew install --cask microsoft-edge',
                }
                tip = install_tips.get(self.browser_type, '')
                full_error = f"{error_msg}\n\n💡 安装命令（macOS）：{tip}" if tip else error_msg
                raise Exception(full_error)
            if self.browser_type == 'chrome':
                from selenium.webdriver.chrome.options import Options
                from selenium.webdriver.chrome.service import Service
                from webdriver_manager.chrome import ChromeDriverManager

                options = Options()
                if self.headless:
                    options.add_argument('--headless')
                options.add_argument('--disable-blink-features=AutomationControlled')
                options.add_argument('--disable-gpu')
                options.add_argument('--no-sandbox')
                options.add_argument('--disable-dev-shm-usage')
                options.add_argument('--window-size=1920,1080')
                
                # 禁用自动化特征检测
                options.add_experimental_option('excludeSwitches', ['enable-automation'])
                options.add_experimental_option('useAutomationExtension', False)
                
                # 禁用密码保存和泄露提醒（解决弹框遮挡元素的问题）
                prefs = {
                    'credentials_enable_service': False,  # 禁用密码保存服务
                    'profile.password_manager_enabled': False,  # 禁用密码管理器
                    'profile.default_content_setting_values.notifications': 2,  # 禁用通知
                    'autofill.profile_enabled': False,  # 禁用自动填充
                    'profile.default_content_setting_values.automatic_downloads': 1,  # 允许自动下载
                    'password_manager_leak_detection': False,  # 禁用密码泄露检测（prefs级别）
                    'safebrowsing.enabled': False,  # 禁用安全浏览（可能触发密码警告）
                }
                options.add_experimental_option('prefs', prefs)
                
                # 禁用密码泄露检查和其他安全警告（更全面的设置）
                options.add_argument('--disable-features=PasswordLeakDetection')  # 禁用密码泄露检测
                options.add_argument('--disable-features=PrivacySandboxSettings4')  # 禁用隐私沙盒
                options.add_argument('--disable-features=TranslateUI')  # 禁用翻译提示
                options.add_argument('--disable-infobars')  # 禁用信息栏
                options.add_argument('--disable-save-password-bubble')  # 禁用保存密码气泡
                options.add_argument('--disable-password-generation')  # 禁用密码生成
                options.add_argument('--disable-password-manager-reauthentication')  # 禁用密码管理器重新认证
                
                # 禁用密码泄露检查和其他安全警告（更全面的设置）
                options.add_experimental_option('excludeSwitches', ['enable-automation', 'enable-logging'])
                options.add_argument('--disable-popup-blocking')  # 禁用弹窗拦截（避免某些警告）
                options.add_argument('--disable-notifications')  # 禁用所有通知
                options.add_argument('--ignore-certificate-errors')  # 忽略HTTPS证书错误
                options.add_argument('--ignore-ssl-errors')  # 忽略SSL错误

                # 使用缓存优先策略
                service = Service(ChromeDriverManager().install())
                self.driver = webdriver.Chrome(service=service, options=options)

            elif self.browser_type == 'firefox':
                from selenium.webdriver.firefox.options import Options
                from selenium.webdriver.firefox.service import Service
                from webdriver_manager.firefox import GeckoDriverManager

                options = Options()
                if self.headless:
                    options.add_argument('--headless')
                options.add_argument('--width=1920')
                options.add_argument('--height=1080')
                
                # 性能优化：禁用不必要的功能加快启动速度
                options.set_preference('browser.cache.disk.enable', False)
                options.set_preference('browser.cache.memory.enable', True)
                options.set_preference('browser.cache.offline.enable', False)
                options.set_preference('network.http.use-cache', False)
                options.set_preference('browser.startup.homepage', 'about:blank')
                options.set_preference('startup.homepage_welcome_url', 'about:blank')
                options.set_preference('startup.homepage_welcome_url.additional', 'about:blank')
                # 禁用自动更新检查
                options.set_preference('app.update.auto', False)
                options.set_preference('app.update.enabled', False)
                # 禁用扩展和插件检查
                options.set_preference('extensions.update.enabled', False)
                options.set_preference('extensions.update.autoUpdateDefault', False)
                
                # 忽略HTTPS证书错误
                options.set_preference('network.http.use-cache', False)
                options.set_preference('network.http.accept_unknown_certificate_issuer', True)
                options.set_preference('network.stricttransportsecurity.preloadlist', False)
                options.set_preference('browser.ssl_override_behavior', 2)  # 忽略所有SSL错误

                # 使用缓存优先策略
                service = Service(GeckoDriverManager().install())
                self.driver = webdriver.Firefox(service=service, options=options)

            elif self.browser_type == 'edge':
                from selenium.webdriver.edge.options import Options
                from selenium.webdriver.edge.service import Service
                from webdriver_manager.microsoft import EdgeChromiumDriverManager

                options = Options()
                if self.headless:
                    options.add_argument('--headless')
                options.add_argument('--disable-blink-features=AutomationControlled')
                options.add_argument('--window-size=1920,1080')
                options.add_argument('--ignore-certificate-errors')  # 忽略HTTPS证书错误
                options.add_argument('--ignore-ssl-errors')  # 忽略SSL错误

                # 使用缓存优先策略，7天内不重新下载
                service = Service(EdgeChromiumDriverManager().install())
                self.driver = webdriver.Edge(service=service, options=options)

            elif self.browser_type == 'safari':
                # Safari 不支持 headless 模式
                # 需要先启用：sudo safaridriver --enable
                # 并在 Safari 设置 -> 开发菜单中启用"允许远程自动化"
                try:
                    self.driver = webdriver.Safari()
                    self.driver.set_window_size(1920, 1080)
                except Exception as e:
                    error_msg = str(e)
                    if 'Could not create a session' in error_msg or 'InvalidSessionIdException' in error_msg:
                        raise Exception(
                            "Safari 远程自动化未启用。\n\n"
                            "请按以下步骤配置：\n"
                            "1. 在终端执行: sudo safaridriver --enable\n"
                            "2. 打开 Safari → 设置 → 高级 → 勾选'在菜单栏中显示开发菜单'\n"
                            "3. Safari 菜单栏 → 开发 → 勾选'允许远程自动化'\n\n"
                            f"原始错误: {error_msg}"
                        )
                    raise

            else:
                # 默认使用Chrome
                from selenium.webdriver.chrome.options import Options
                from selenium.webdriver.chrome.service import Service
                from webdriver_manager.chrome import ChromeDriverManager

                options = Options()
                if self.headless:
                    options.add_argument('--headless')
                options.add_argument('--disable-blink-features=AutomationControlled')
                options.add_argument('--disable-gpu')
                options.add_argument('--no-sandbox')
                options.add_argument('--disable-dev-shm-usage')
                options.add_argument('--window-size=1920,1080')
                
                # 禁用自动化特征检测
                options.add_experimental_option('excludeSwitches', ['enable-automation'])
                options.add_experimental_option('useAutomationExtension', False)
                
                # 禁用密码保存和泄露提醒（解决弹框遮挡元素的问题）
                prefs = {
                    'credentials_enable_service': False,  # 禁用密码保存服务
                    'profile.password_manager_enabled': False,  # 禁用密码管理器
                    'profile.default_content_setting_values.notifications': 2,  # 禁用通知
                    'autofill.profile_enabled': False,  # 禁用自动填充
                    'profile.default_content_setting_values.automatic_downloads': 1,  # 允许自动下载
                }
                options.add_experimental_option('prefs', prefs)
                
                # 禁用密码泄露检查和其他安全警告
                options.add_argument('--disable-features=PasswordLeakDetection')  # 禁用密码泄露检测
                options.add_argument('--disable-features=PrivacySandboxSettings4')  # 禁用隐私沙盒
                options.add_argument('--disable-features=TranslateUI')  # 禁用翻译提示
                options.add_argument('--disable-infobars')  # 禁用信息栏

                service = Service(ChromeDriverManager().install())
                self.driver = webdriver.Chrome(service=service, options=options)

            # 设置隐式等待
            self.driver.implicitly_wait(3)

            logger.info(f"浏览器启动成功: {self.browser_type}, headless={self.headless}")

        except Exception as e:
            logger.error(f"启动浏览器失败: {str(e)}")
            raise

    def stop(self):
        """关闭浏览器"""
        try:
            if self.driver:
                self.driver.quit()
            logger.info("浏览器已关闭")
        except Exception as e:
            logger.error(f"关闭浏览器失败: {str(e)}")

    def _get_locator(self, locator_strategy: str, locator_value: str) -> Tuple[str, str]:
        """
        转换定位策略为Selenium的By类型

        Args:
            locator_strategy: 定位策略名称
            locator_value: 定位值

        Returns:
            (By类型, 定位值)
        """
        strategy_map = {
            'id': By.ID,
            'css': By.CSS_SELECTOR,
            'css selector': By.CSS_SELECTOR,
            'xpath': By.XPATH,
            'name': By.NAME,
            'class': By.CLASS_NAME,
            'class name': By.CLASS_NAME,
            'tag': By.TAG_NAME,
            'tag name': By.TAG_NAME,
            'link text': By.LINK_TEXT,
            'partial link text': By.PARTIAL_LINK_TEXT
        }

        by_type = strategy_map.get(locator_strategy.lower(), By.CSS_SELECTOR)

        # 处理特殊情况
        if locator_strategy.lower() == 'text':
            # Selenium不支持直接的text定位，转换为XPath
            return By.XPATH, f"//*[contains(text(), '{locator_value}')]"
            
        elif locator_strategy.lower() == 'id' and not locator_value.startswith('#'):
            # ID定位直接使用值
            return by_type, locator_value
            
        elif locator_strategy.lower() == 'css' and locator_value.startswith('#'):
            # CSS选择器
            return by_type, locator_value
            
        # 自动检测XPath (如果策略不是xpath但值看起来像xpath)
        if locator_strategy.lower() not in ['xpath'] and (locator_value.startswith('//') or locator_value.startswith('(') or locator_value.startswith('xpath=')):
            if locator_value.startswith('xpath='):
                locator_value = locator_value[6:]
            return By.XPATH, locator_value

        return by_type, locator_value

    def _resolve_candidate(self, driver, strategy, value, backups):
        """按候选定位链解析最佳定位器，返回 (strategy, value)。"""
        from .locator_candidates import choose_locator

        def count_fn(s, v):
            try:
                by, val = self._get_locator(s, v)
                return len(driver.find_elements(by, val))
            except Exception:
                return 0

        return choose_locator(strategy, value, backups, count_fn)

    # ----- 动态自愈定位（P0）-----
    # 自愈 LLM 配置解析回退链：优先专用 ui_self_heal 角色；
    # 若不存在则自动跟随 browser_use_text（UI/浏览器场景模型）。
    _HEAL_ROLE_FALLBACK = ['ui_self_heal', 'browser_use_text']

    def _resolve_heal_config(self):
        """按需解析自愈 LLM 配置：优先用传入实例，否则按回退链取激活配置。

        回退链见 _HEAL_ROLE_FALLBACK：ui_self_heal（可选专用）→ browser_use_text
        （自动跟随用户已有的浏览器模型配置）。两者皆无则自愈关闭（None）。
        """
        if getattr(self, 'heal_config', None) is not None:
            return self.heal_config
        try:
            from apps.requirement_analysis.models import AIModelConfig
            cfg = None
            for role in self._HEAL_ROLE_FALLBACK:
                cfg = AIModelConfig.objects.filter(role=role, is_active=True).first()
                if cfg:
                    break
            self.heal_config = cfg
            return cfg
        except Exception as e:
            logger.warning(f"⚠️ 解析自愈 LLM 配置失败: {e}")
            return None

    def _can_self_heal(self):
        if not getattr(self, 'enable_self_heal', False):
            return False
        cfg = getattr(self, 'heal_config', None)
        if cfg is None:
            cfg = self._resolve_heal_config()
        return cfg is not None and getattr(self, '_self_heal_count', 0) < getattr(self, 'max_self_heal', 3)

    def _do_self_heal(self, element_name, action_type, backups, locator_strategy, locator_value, element=None):
        """调用 self_heal 模块；成功返回 (new_strategy, new_value) 并计数（D3），失败返回 None。

        element 为触发自愈的 Element 实例时，成功会把新定位器沉淀回
        element.backup_locators（D2 沉淀，减少后续 LLM 调用）。
        """
        self._self_heal_attempts += 1
        from .self_heal import self_heal_locator
        original = [{'strategy': locator_strategy, 'value': locator_value}] + list(backups or [])
        try:
            result = self_heal_locator(self.driver, element_name, action_type, original, self.heal_config)
        except Exception as e:
            logger.warning(f"⚠️ 自愈异常: {e}")
            return None
        if result:
            self._self_heal_count += 1
            logger.info(f"✅ 自愈定位成功：{locator_strategy}={locator_value} → {result[0]}={result[1]}")
            self._writeback_healed_locator(element, result)
        return result

    def _writeback_healed_locator(self, element, healed):
        """自愈成功后把新定位器沉淀回 Element.backup_locators（D2 沉淀，减少后续 LLM 调用）。

        去重；用 try/except 包裹，任何异常只告警不阻断执行。
        """
        try:
            if element is None or not hasattr(element, 'backup_locators'):
                return
            backups = list(element.backup_locators or [])
            new = {'strategy': healed[0], 'value': healed[1]}
            if any(b.get('strategy') == new['strategy'] and b.get('value') == new['value'] for b in backups):
                return
            backups.append(new)
            element.backup_locators = backups
            element.save(update_fields=['backup_locators'])
            logger.info(f"📝 自愈定位已沉淀回 Element#{getattr(element, 'id', '?')} 的 backup_locators")
        except Exception as e:
            logger.warning(f"⚠️ 自愈定位回写 backup_locators 失败(不影响执行): {e}")

    def get_self_heal_stats(self):
        """D3 观测：返回本次执行的自愈触发/成功统计。"""
        _count = getattr(self, '_self_heal_count', 0)
        _attempts = getattr(self, '_self_heal_attempts', 0)
        return {
            'enabled': bool(getattr(self, 'enable_self_heal', False)),
            'attempts': _attempts,
            'successes': _count,
            'success_rate': round(_count / _attempts * 100, 1) if _attempts else 0.0,
        }

    def _make_locator_fn(self, by_type, by_value, action_type, element_name):
        """构造 wait.until 用的 locator 可调用对象；返回 (fn, is_dropdown)。"""
        is_dropdown = ('dropdown' in by_value.lower() or 'el-select' in by_value.lower()
                      or '下拉' in element_name or '选项' in element_name)
        if is_dropdown:
            def find_visible_element(driver):
                elements = driver.find_elements(by_type, by_value)
                for elem in elements:
                    if elem.is_displayed():
                        return elem
                return False
            return find_visible_element, True
        if action_type == 'click':
            return EC.element_to_be_clickable((by_type, by_value)), False
        return EC.presence_of_element_located((by_type, by_value)), False

    def _locate_element(self, wait, locator_strategy, locator_value, action_type, element_name, backups):
        """定位元素；候选取链全失败时若开启自愈，交由 LLM 兜底重定位一次。
        返回 (element, healed_locator_or_None)。"""
        by_type, by_value = self._get_locator(locator_strategy, locator_value)
        locator_fn, _ = self._make_locator_fn(by_type, by_value, action_type, element_name)
        try:
            return wait.until(locator_fn), None
        except (NoSuchElementException, ElementNotInteractableException, TimeoutException):
            if self._can_self_heal():
                healed = self._do_self_heal(element_name, action_type, backups, locator_strategy, locator_value,
                                           element=step)
                if healed:
                    new_strategy, new_value = healed
                    new_by, new_val = self._get_locator(new_strategy, new_value)
                    new_fn, _ = self._make_locator_fn(new_by, new_val, action_type, element_name)
                    try:
                        return wait.until(new_fn), healed
                    except Exception:
                        # 自愈后仍失败：沿用原始异常语义（不再重试，避免死循环）
                        pass
            raise

    def execute_step(self, step, element_data: Dict) -> Tuple[bool, str, Optional[str]]:
        """
        执行单个测试步骤

        Args:
            step: 测试步骤对象
            element_data: 元素数据字典 {locator_strategy, locator_value, name}

        Returns:
            (是否成功, 日志信息, 截图base64)
        """
        logger.debug(f"\n🔵 开始执行步骤: action_type={step.action_type}")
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
                time.sleep(wait_seconds)
                execution_time = round(time.time() - start_time, 2)
                return True, format_wait_log(wait_seconds, execution_time), None

            elif action_type == 'screenshot':
                screenshot = self.driver.get_screenshot_as_png()
                screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                execution_time = round(time.time() - start_time, 2)
                return True, format_screenshot_log(execution_time), screenshot_base64

            elif action_type == 'switchTab':
                timeout = compute_switch_tab_timeout(step.wait_time)

                start_wait = time.time()
                current_handle = self.driver.current_window_handle
                target_index = -1

                while True:
                    handles = self.driver.window_handles
                    target_index = -1
                    should_switch = False

                    if resolved_input_value and str(resolved_input_value).isdigit():
                        idx = int(resolved_input_value)
                        if 0 <= idx < len(handles):
                            target_index = idx
                            should_switch = True
                    else:
                        target_index = -1
                        if handles[-1] != current_handle:
                            should_switch = True
                        elif len(handles) == 1 and handles[0] == current_handle:
                            should_switch = False
                        else:
                            should_switch = False

                    if should_switch:
                        break

                    if time.time() - start_wait > timeout:
                        break

                    time.sleep(0.5)

                handles = self.driver.window_handles
                if target_index == -1:
                    self.driver.switch_to.window(handles[-1])
                    final_target_index = len(handles) - 1
                else:
                    self.driver.switch_to.window(handles[target_index])
                    final_target_index = target_index

                execution_time = round(time.time() - start_time, 2)
                return True, format_switch_tab_log(final_target_index, len(handles),
                                                    self.driver.title, execution_time), None

            # 其他操作需要元素定位器
            locator_strategy = element_data.get('locator_strategy', 'css')
            locator_value = element_data.get('locator_value', '')
            element_name = element_data.get('name', '未知元素')

            # 候选定位链回退：主定位器未精确命中时，依次尝试 backup_locators
            backups = element_data.get('backup_locators') or []
            if backups:
                try:
                    locator_strategy, locator_value = self._resolve_candidate(
                        self.driver, locator_strategy, locator_value, backups)
                except Exception:
                    pass

            # 获取强制操作选项
            force_action = element_data.get('force_action', False)

            # 计算超时时间
            timeout_seconds = compute_timeout(element_data.get('wait_timeout'), step.wait_time, for_selenium=True)

            # 获取定位器
            by_type, by_value = self._get_locator(locator_strategy, locator_value)

            # 根据操作类型选择合适的等待条件
            wait = WebDriverWait(self.driver, timeout_seconds)
            from selenium.common.exceptions import StaleElementReferenceException
            
            # 定位元素；候选取链全失败时若开启自愈，交由 LLM 兜底重定位一次
            element, healed = self._locate_element(
                wait, locator_strategy, locator_value, action_type, element_name, backups)
            if healed:
                # 自愈成功：更新定位器，让后续 stale 重试（511+）用新定位器重定位
                locator_strategy, locator_value = healed
                by_type, by_value = self._get_locator(locator_strategy, locator_value)

            # 执行操作（添加 stale element 重试机制）
            execution_time = 0
            max_retries = 3

            if action_type == 'click':
                for attempt in range(max_retries):
                    try:
                        # 如果启用强制操作或元素不可见，使用JavaScript点击
                        if force_action or not element.is_displayed():
                            self.driver.execute_script("arguments[0].click();", element)
                            execution_time = round(time.time() - start_time, 2)
                            return True, format_click_log_success(
                                element_name, locator_strategy, locator_value,
                                timeout_seconds, execution_time,
                                extra=f"  - 强制操作: 是（使用JavaScript点击）\n" if force_action else ""), None
                        else:
                            # 对于下拉框选项，滚动到中心位置
                            if 'dropdown' in by_value.lower() or 'el-select' in by_value.lower() or '下拉' in element_name or '选项' in element_name:
                                self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
                            else:
                                self.driver.execute_script("arguments[0].scrollIntoView(true);", element)
                            time.sleep(0.3)  # 等待滚动完成
                            element.click()
                            execution_time = round(time.time() - start_time, 2)
                            return True, format_click_log_success(
                                element_name, locator_strategy, locator_value,
                                timeout_seconds, execution_time), None
                    except StaleElementReferenceException:
                        if attempt < max_retries - 1:
                            # 重新定位元素
                            logger.warning(f"⚠️ 元素过期（Stale Element），正在重试... (尝试 {attempt + 2}/{max_retries})")
                            # 增加等待时间，让页面 DOM 稳定（对于 Vue/React 应用很重要）
                            wait_time = 1.0 if attempt == 0 else 1.5  # 第一次重试等1秒，第二次重试等1.5秒
                            logger.info(f"等待 {wait_time}秒 让页面稳定...")
                            time.sleep(wait_time)

                            # 根据类型重新定位
                            if 'dropdown' in by_value.lower() or 'el-select' in by_value.lower():
                                def find_visible_element(driver):
                                    elements = driver.find_elements(by_type, by_value)
                                    for elem in elements:
                                        if elem.is_displayed():
                                            return elem
                                    return False
                                element = wait.until(find_visible_element)
                            else:
                                element = wait.until(EC.element_to_be_clickable((by_type, by_value)))

                            # 等待元素状态稳定（确保 DOM 不再变化）
                            time.sleep(0.3)
                            logger.info(f"✓ 元素重新定位成功: '{element_name}'")
                        else:
                            raise
                    except Exception as click_error:
                        # 如果点击失败且是下拉框选项，尝试使用 JavaScript 点击
                        if attempt < max_retries - 1 and ('not visible' in str(click_error).lower() or 'not interactable' in str(click_error).lower()):
                            logger.warning(f"元素不可交互，尝试使用 JavaScript 点击... ({attempt + 1}/{max_retries})")
                            try:
                                self.driver.execute_script("arguments[0].click();", element)
                                execution_time = round(time.time() - start_time, 2)
                                return True, format_click_log_success(
                                    element_name, locator_strategy, locator_value,
                                    timeout_seconds, execution_time,
                                    extra="  - 方法: JavaScript点击（stale retry fallback）\n"), None
                            except Exception as exc:
                                logger.debug("JavaScript 点击回退失败 (attempt %s): %s", attempt + 1, exc)
                                if attempt < max_retries - 1:
                                    time.sleep(0.5)
                                    if 'dropdown' in by_value.lower() or 'el-select' in by_value.lower():
                                        element = wait.until(EC.visibility_of_element_located((by_type, by_value)))
                                    else:
                                        element = wait.until(EC.element_to_be_clickable((by_type, by_value)))
                                else:
                                    raise
                        else:
                            raise

            elif action_type == 'fill':
                # 清空并输入文本（添加 stale element 重试）
                from selenium.common.exceptions import StaleElementReferenceException
                for attempt in range(max_retries):
                    try:
                        if force_action or not element.is_displayed():
                            self.driver.execute_script(f"arguments[0].value = '{resolved_input_value}';", element)
                            self.driver.execute_script("""
                                arguments[0].dispatchEvent(new Event('input', { bubbles: true }));
                                arguments[0].dispatchEvent(new Event('change', { bubbles: true }));
                            """, element)
                            execution_time = round(time.time() - start_time, 2)
                            js_fill = True
                        else:
                            element.clear()
                            element.send_keys(resolved_input_value)
                            execution_time = round(time.time() - start_time, 2)
                            js_fill = False

                        time.sleep(0.3)
                        return True, format_fill_log_success(
                            element_name, locator_strategy, locator_value,
                            resolved_input_value, step.input_value,
                            timeout_seconds, execution_time,
                            force_action=force_action, js_fill=js_fill), None
                    except StaleElementReferenceException:
                        if attempt < max_retries - 1:
                            logger.warning(f"⚠️ 元素过期（Stale Element），正在重试... (尝试 {attempt + 2}/{max_retries})")
                            # 增加等待时间，让页面 DOM 稳定
                            wait_time = 1.0 if attempt == 0 else 1.5
                            logger.info(f"等待 {wait_time}秒 让页面稳定...")
                            time.sleep(wait_time)
                            element = wait.until(EC.presence_of_element_located((by_type, by_value)))
                            time.sleep(0.3)  # 确保元素状态稳定
                            logger.info(f"✓ 元素重新定位成功")
                        else:
                            raise

            elif action_type == 'keyPress':
                from selenium.common.exceptions import StaleElementReferenceException
                key_value = normalize_key_value(getattr(step, 'key_value', ''))
                keys_seq, _resolved = selenium_keys_for(key_value)
                for attempt in range(max_retries):
                    try:
                        element.send_keys(*keys_seq)
                        execution_time = round(time.time() - start_time, 2)
                        time.sleep(0.3)
                        return True, format_key_press_log_success(
                            element_name, locator_strategy, locator_value,
                            key_value, timeout_seconds, execution_time), None
                    except StaleElementReferenceException:
                        if attempt < max_retries - 1:
                            logger.warning(f"⚠️ 元素过期（Stale Element），正在重试... (尝试 {attempt + 2}/{max_retries})")
                            time.sleep(1.0 if attempt == 0 else 1.5)
                            element = wait.until(EC.presence_of_element_located((by_type, by_value)))
                            time.sleep(0.3)
                        else:
                            raise

            elif action_type == 'getText':
                from selenium.common.exceptions import StaleElementReferenceException
                for attempt in range(max_retries):
                    try:
                        text = element.text
                        execution_time = round(time.time() - start_time, 2)
                        return True, format_get_text_log_success(
                            element_name, locator_strategy, locator_value,
                            text, timeout_seconds, execution_time), None
                    except StaleElementReferenceException:
                        if attempt < max_retries - 1:
                            logger.warning(f"⚠️ 元素过期（Stale Element），正在重试... (尝试 {attempt + 2}/{max_retries})")
                            # 增加等待时间，让页面 DOM 稳定
                            wait_time = 1.0 if attempt == 0 else 1.5
                            logger.info(f"等待 {wait_time}秒 让页面稳定...")
                            time.sleep(wait_time)
                            element = wait.until(EC.presence_of_element_located((by_type, by_value)))
                            time.sleep(0.3)  # 确保元素状态稳定
                            logger.info(f"✓ 元素重新定位成功")
                        else:
                            raise

            elif action_type == 'waitFor':
                wait.until(EC.visibility_of_element_located((by_type, by_value)))
                execution_time = round(time.time() - start_time, 2)
                return True, format_wait_for_log_success(
                    element_name, locator_strategy, locator_value,
                    timeout_seconds, execution_time), None

            elif action_type == 'hover':
                if force_action or not element.is_displayed():
                    self.driver.execute_script("""
                        var event = new MouseEvent('mouseover', {
                            'view': window,
                            'bubbles': true,
                            'cancelable': true
                        });
                        arguments[0].dispatchEvent(event);
                    """, element)
                    execution_time = round(time.time() - start_time, 2)
                    return True, format_hover_log_success(
                        element_name, locator_strategy, locator_value,
                        timeout_seconds, execution_time,
                        force_action=force_action, js_hover=True), None
                else:
                    actions = ActionChains(self.driver)
                    actions.move_to_element(element).perform()
                    execution_time = round(time.time() - start_time, 2)
                    return True, format_hover_log_success(
                        element_name, locator_strategy, locator_value,
                        timeout_seconds, execution_time), None

            elif action_type == 'scroll':
                self.driver.execute_script("arguments[0].scrollIntoView(true);", element)
                time.sleep(0.3)
                execution_time = round(time.time() - start_time, 2)
                return True, format_scroll_log_success(
                    element_name, locator_strategy, locator_value,
                    timeout_seconds, execution_time), None

            elif action_type == 'assert':
                if step.assert_type == 'textContains':
                    text = element.text
                    if resolved_assert_value in text:
                        return True, format_assert_success('textContains', resolved_assert_value, step.assert_value), None
                    else:
                        log = format_assert_failure('textContains', resolved_assert_value, text, original_value=step.assert_value)
                        screenshot = self.driver.get_screenshot_as_png()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'textEquals':
                    text = element.text
                    if text == resolved_assert_value:
                        return True, format_assert_success('textEquals', resolved_assert_value, step.assert_value), None
                    else:
                        log = format_assert_failure('textEquals', resolved_assert_value, text, original_value=step.assert_value)
                        screenshot = self.driver.get_screenshot_as_png()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'isVisible':
                    is_visible = element.is_displayed()
                    if is_visible:
                        return True, f"✓ 断言通过: 元素 '{element_name}' 可见", None
                    else:
                        log = format_assert_failure('isVisible', element_name, element_name=element_name)
                        screenshot = self.driver.get_screenshot_as_png()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'exists':
                    return True, f"✓ 断言通过: 元素 '{element_name}' 存在", None

                elif step.assert_type == 'urlContains':
                    current_url = self.driver.current_url
                    if resolved_assert_value in current_url:
                        return True, format_assert_success('urlContains', resolved_assert_value, step.assert_value), None
                    else:
                        log = format_assert_failure('urlContains', resolved_assert_value, current_url, original_value=step.assert_value)
                        screenshot = self.driver.get_screenshot_as_png()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'urlEquals':
                    current_url = self.driver.current_url
                    if current_url == resolved_assert_value:
                        return True, format_assert_success('urlEquals', resolved_assert_value, step.assert_value), None
                    else:
                        log = format_assert_failure('urlEquals', resolved_assert_value, current_url, original_value=step.assert_value)
                        screenshot = self.driver.get_screenshot_as_png()
                        screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                        return False, log, screenshot_base64

                elif step.assert_type == 'hasAttribute':
                    attr_name = resolved_assert_value
                    attr_value = step.assert_expected or ''
                    actual_value = element.get_attribute(attr_name)
                    if attr_value:
                        if actual_value == attr_value:
                            return True, f"✓ 断言通过: 元素 '{element_name}' 属性 '{attr_name}' 值为 '{attr_value}'", None
                        else:
                            log = f"✗ 断言失败: 元素 '{element_name}' 属性 '{attr_name}' 期望值 '{attr_value}'，实际值 '{actual_value}'"
                            screenshot = self.driver.get_screenshot_as_png()
                            screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                            return False, log, screenshot_base64
                    else:
                        if actual_value is not None:
                            return True, f"✓ 断言通过: 元素 '{element_name}' 具有属性 '{attr_name}'", None
                        else:
                            log = f"✗ 断言失败: 元素 '{element_name}' 不具有属性 '{attr_name}'"
                            screenshot = self.driver.get_screenshot_as_png()
                            screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
                            return False, log, screenshot_base64

            else:
                log = f"⚠ 未知的操作类型: {action_type}"
                return True, log, None

        except TimeoutException as e:
            execution_time = round(time.time() - start_time, 2)
            
            # 🔍 调试：打印TimeoutException的所有属性
            logger.debug(f"\n" + "=" * 60)
            logger.debug(f"🔍 Selenium TimeoutException 调试信息:")
            logger.debug(f"  type(e): {type(e)}")
            logger.debug(f"  str(e): {repr(str(e))}")
            logger.debug(f"  repr(e): {repr(e)}")
            logger.debug(f"  hasattr msg: {hasattr(e, 'msg')}")
            if hasattr(e, 'msg'):
                logger.debug(f"    e.msg = {repr(e.msg)}")
            logger.debug(f"  hasattr args: {hasattr(e, 'args')}")
            if hasattr(e, 'args'):
                logger.debug(f"    e.args = {e.args}")
            logger.debug(f"  hasattr stacktrace: {hasattr(e, 'stacktrace')}")
            if hasattr(e, 'stacktrace'):
                logger.debug(f"    e.stacktrace = {repr(e.stacktrace)[:200]}")
            logger.debug(f"  hasattr screen: {hasattr(e, 'screen')}")
            if hasattr(e, 'screen'):
                logger.debug(f"    e.screen = {type(e.screen)}")
            logger.debug(f"  e.__dict__ = {e.__dict__}")
            logger.debug(f"  dir(e) = {[attr for attr in dir(e) if not attr.startswith('_')]}")
            
            # 尝试获取Python的traceback信息
            tb_str = ''.join(traceback.format_tb(e.__traceback__))
            logger.debug(f"  Python traceback:\n{tb_str}")
            logger.debug(f"=" * 60 + "\n")
            
            # 提取TimeoutException的完整堆栈信息（类似Playwright的显示方式）
            error_parts = []
            
            # 1. 基本错误信息
            base_msg = str(e).strip()
            if base_msg and base_msg not in ['', 'Message:', 'Message: ', 'Message']:
                error_parts.append(base_msg)
            else:
                # 如果str(e)为空，说明是标准的超时异常
                error_parts.append(f"TimeoutException: 等待元素超时")
            
            # 2. 尝试从msg属性获取详细信息
            if hasattr(e, 'msg') and e.msg:
                msg_str = str(e.msg).strip()
                if msg_str and msg_str not in ['', 'Message:', 'Message: ', 'Message']:
                    if msg_str not in error_parts:
                        error_parts.append(msg_str)
            
            # 3. 从args获取
            if hasattr(e, 'args') and len(e.args) > 0 and e.args[0]:
                args_str = str(e.args[0]).strip()
                if args_str and args_str not in ['', 'Message:', 'Message: ', 'Message']:
                    if args_str not in error_parts:
                        error_parts.append(args_str)
            
            # 4. 如果有stacktrace，添加堆栈信息（类似Playwright的格式）
            if hasattr(e, 'stacktrace') and e.stacktrace:
                stacktrace_str = str(e.stacktrace).strip()
                if stacktrace_str:
                    error_parts.append(f"\nSelenium堆栈跟踪:\n{stacktrace_str}")
            
            # 4.5. 添加Python的traceback信息（这个总是可用的）
            try:
                tb_lines = traceback.format_tb(e.__traceback__)
                if tb_lines:
                    # 只取最后2层堆栈（最相关的部分）
                    relevant_tb = tb_lines[-2:] if len(tb_lines) >= 2 else tb_lines
                    tb_str = ''.join(relevant_tb).strip()
                    if tb_str:
                        # 提取等待条件信息（从堆栈中）
                        wait_condition = "未知条件"
                        if 'EC.visibility_of_element_located' in tb_str:
                            wait_condition = "等待元素可见 (visibility_of_element_located)"
                        elif 'EC.element_to_be_clickable' in tb_str:
                            wait_condition = "等待元素可点击 (element_to_be_clickable)"
                        elif 'EC.presence_of_element_located' in tb_str:
                            wait_condition = "等待元素存在 (presence_of_element_located)"
                        
                        error_parts.append(f"\n等待条件: {wait_condition}")
                        error_parts.append(f"\n调用堆栈:\n{tb_str}")
            except Exception as e:
                logger.warning(f"Failed to extract traceback info: {e}")
            if len(error_parts) == 0 or (len(error_parts) == 1 and 'TimeoutException' in error_parts[0]):
                # 添加操作相关的上下文
                if action_type == 'click':
                    error_parts.append(f"等待元素可点击失败（超时{timeout_seconds}秒）")
                elif action_type == 'fill':
                    error_parts.append(f"等待输入框可用失败（超时{timeout_seconds}秒）")
                elif action_type == 'waitFor':
                    error_parts.append(f"等待元素出现失败（超时{timeout_seconds}秒）")
            
            # 合并所有错误信息
            error_msg = '\n'.join(error_parts)

            log = format_timeout_error(element_name, locator_strategy, locator_value,
                                        timeout_seconds, execution_time, error_msg)

            # 捕获失败截图
            screenshot_base64 = None
            try:
                screenshot = self.driver.get_screenshot_as_png()
                screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
            except Exception as e:
                logger.warning(f"Failed to capture error screenshot: {e}")

            return False, log, screenshot_base64

        except Exception as e:
            logger.debug(f"\n🚨🚨🚨 捕获到 Selenium 异常！开始调试... 🚨🚨🚨\n")
            execution_time = round(time.time() - start_time, 2)

            # 提取详细的错误信息（改进版 - 添加调试日志）
            error_type = type(e).__name__
            error_msg = ""

            # 🔍 调试：打印异常对象的所有信息（使用 print 确保一定输出到控制台）
            logger.debug(f"\n" + "=" * 60)
            logger.debug(f"🔍 Selenium 异常调试信息 (selenium_engine.py):")
            logger.debug(f"  异常类型: {error_type}")
            logger.debug(f"  str(e): {repr(str(e))}")
            logger.debug(f"  hasattr msg: {hasattr(e, 'msg')}")
            if hasattr(e, 'msg'):
                logger.debug(f"  e.msg 值: {repr(e.msg)}")
                logger.debug(f"  e.msg 类型: {type(e.msg)}")
            logger.debug(f"  hasattr args: {hasattr(e, 'args')}")
            if hasattr(e, 'args'):
                logger.debug(f"  e.args 长度: {len(e.args)}")
                logger.debug(f"  e.args 内容: {e.args}")
            logger.debug(f"  hasattr stacktrace: {hasattr(e, 'stacktrace')}")
            if hasattr(e, 'stacktrace') and e.stacktrace:
                logger.debug(f"  e.stacktrace 前200字符: {str(e.stacktrace)[:200]}")
            logger.debug(f"  dir(e): {[attr for attr in dir(e) if not attr.startswith('_')]}")
            logger.debug(f"=" * 60 + "\n")

            # 定义无意义的错误信息列表
            meaningless_messages = ['', 'Message', 'Message:', 'Message: ', 'Message:\n']

            # 尝试提取更详细的 Selenium 异常信息
            try:
                # 优先级1: 从 msg 属性获取（Selenium 异常的主要信息源）
                if hasattr(e, 'msg') and e.msg:
                    temp = str(e.msg).strip()
                    if temp not in meaningless_messages:
                        error_msg = temp
                        logger.debug(f"✓ 从 e.msg 提取到错误: {error_msg[:100]}")

                # 优先级2: 从 args 获取
                if not error_msg and hasattr(e, 'args') and len(e.args) > 0 and e.args[0]:
                    temp = str(e.args[0]).strip()
                    if temp not in meaningless_messages:
                        error_msg = temp
                        logger.debug(f"✓ 从 e.args[0] 提取到错误: {error_msg[:100]}")

                # 优先级3: 使用 str(e)，但排除无意义的值
                if not error_msg:
                    temp = str(e).strip()
                    if temp not in meaningless_messages:
                        error_msg = temp
                        logger.debug(f"✓ 从 str(e) 提取到错误: {error_msg[:100]}")

                # 优先级4: 从 stacktrace 提取
                if not error_msg and hasattr(e, 'stacktrace') and e.stacktrace:
                    error_msg = f"详细堆栈:\n{e.stacktrace[:300]}"
                    logger.debug(f"✓ 从 e.stacktrace 提取到错误")

                # 优先级5: 从 __dict__ 提取有用信息
                if not error_msg and hasattr(e, '__dict__'):
                    useful_attrs = {k: v for k, v in e.__dict__.items()
                                   if v is not None and not k.startswith('_') and k not in ['msg', 'args', 'stacktrace']}
                    if useful_attrs:
                        error_msg = f"异常属性: {useful_attrs}"
                        logger.debug(f"✓ 从 e.__dict__ 提取到错误")

                # 如果还是没有，使用默认信息
                if not error_msg:
                    error_msg = f"未知错误 (异常类型: {error_type})"
                    logger.debug(f"⚠️ 无法提取任何有用信息，使用默认错误消息")

            except Exception as extract_error:
                logger.debug(f"⚠️ 提取错误信息时出错: {extract_error}")
                error_msg = f"无法提取详细错误信息 (异常类型: {error_type})"

            # 添加异常类型前缀（如果还没有）
            if error_type not in error_msg and error_type != 'Exception':
                error_msg = f"{error_type}: {error_msg}"

            log = format_execution_error(element_name, locator_strategy, locator_value,
                                          execution_time, error_msg)

            # 打印详细日志便于调试
            logger.error(f"Selenium 步骤执行失败:")
            logger.error(f"  异常类型: {error_type}")
            logger.error(f"  错误信息: {error_msg[:500]}")

            # 捕获失败截图
            screenshot_base64 = None
            try:
                screenshot = self.driver.get_screenshot_as_png()
                screenshot_base64 = f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
            except Exception as e:
                logger.warning(f"Failed to capture error screenshot: {e}")

            return False, log, screenshot_base64

    def navigate(self, url: str) -> Tuple[bool, str]:
        """
        导航到指定URL

        Args:
            url: 目标URL

        Returns:
            (是否成功, 日志信息)
        """
        try:
            self.driver.get(url)

            # 等待页面基本加载完成
            # 在服务器环境（特别是无头模式）需要更长的等待时间
            import platform
            is_linux = platform.system() == 'Linux'

            # 等待 document.readyState 为 complete
            try:
                WebDriverWait(self.driver, 15 if is_linux else 10).until(
                    lambda driver: driver.execute_script("return document.readyState") == "complete"
                )
            except Exception as e:
                # 即使超时也继续执行
                logger.warning(f"Page readyState wait timed out: {e}")

            # 额外等待，确保动态内容加载（Vue/React等SPA应用）
            # 服务器无头模式需要更长的等待时间
            extra_wait = 3 if is_linux else 2
            time.sleep(extra_wait)

            log = f"✓ 成功导航到: {url}\n"
            log += f"  - 等待页面加载完成（基础等待+额外{extra_wait}秒）"
            return True, log
        except Exception as e:
            log = f"✗ 导航失败: {url}\n  - 错误: {str(e)}"
            return False, log

    def capture_screenshot(self) -> str:
        """
        捕获当前页面截图

        Returns:
            截图的base64字符串
        """
        try:
            screenshot = self.driver.get_screenshot_as_png()
            return f"data:image/png;base64,{base64.b64encode(screenshot).decode()}"
        except Exception as e:
            logger.error(f"捕获截图失败: {str(e)}")
            return None
