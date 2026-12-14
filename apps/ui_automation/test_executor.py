"""
UI自动化测试执行服务
支持 Playwright 和 Selenium 测试引擎
"""
import logging
import time
import json
import os
import re
import traceback
import platform
import asyncio
import base64
import tempfile

logger = logging.getLogger(__name__)
from datetime import datetime
from django.utils import timezone
from django.db import connection
from playwright.sync_api import sync_playwright
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.firefox.options import Options as FirefoxOptions
from selenium.webdriver.edge.options import Options as EdgeOptions

from .models import (
    TestSuite, TestExecution, TestCase, TestCaseStep,
    TestCaseExecution, Element
)
from apps.core.variable_resolver import resolve_variables
from .allure_report import UIAllureReportGenerator
from .step_executor_utils import (
    is_native_select_option, is_dropdown_option_playwright, is_el_select_trigger,
    extract_select_option_value, build_select_locator_value,
    build_select_locator_value_xpath, compute_timeout,
    format_assert_success, format_assert_failure,
    format_timeout_error, format_execution_error,
    compute_switch_tab_timeout, normalize_key_value, selenium_keys_for,
)


# 自愈定位使用的 AIModelConfig 角色（与 requirement_analysis 的 AIModelConfig.role 对齐）
# D6-④：回退链常量与自愈公共能力已统一收敛到 self_heal 模块（SelfHealMixin），
# 此处保留别名导出，兼容既有测试的 from-import。
from .self_heal import HEAL_ROLE_FALLBACK as _SELF_HEAL_ROLE_FALLBACK
from .self_heal import SelfHealMixin

# Playwright 抛出的超时异常类型（非内置 TimeoutError，需单独导入）
try:
    from playwright.sync_api import TimeoutError as _PWTimeoutError
except Exception:  # pragma: no cover - Playwright 未安装时降级
    _PWTimeoutError = Exception


class TestExecutor(SelfHealMixin):
    """测试执行器基类"""

    def __init__(self, test_suite, engine='playwright', browser='chrome', headless=False,
                 executed_by=None, enable_self_heal=None, max_self_heal=None, heal_config=None,
                 progress_callback=None, login_credentials=None,
                 case_interval_ms=0, retry_failed_once=True):
        self.test_suite = test_suite
        self.engine = engine
        self.browser = browser
        self.headless = headless
        self.executed_by = executed_by
        # 实时进度回调：每条用例完成后调用 progress_callback(done, total, case_name, status)
        self.progress_callback = progress_callback
        # 编排登录凭据（由 ui_runner 从 source_run 的加密凭据解密传入，仅在内存使用）
        self.login_credentials = login_credentials or {}
        # 跑批节奏与稳定性（编排 execution_config 下发）：
        # case_interval_ms  用例间间隔毫秒（0 = 不等待，上限 60000）；
        # retry_failed_once 用例失败自动重试一次，重试通过标记 flaky（不计硬缺陷）
        self.case_interval_ms = max(0, min(int(case_interval_ms or 0), 60000))
        self.retry_failed_once = bool(retry_failed_once)
        self.execution = None
        self.test_cases = []
        self.results = []
        # 动态自愈定位（P0）：候选定位链全失败时交由 LLM 兜底重定位一次
        # 默认 None → 从配置中心「UI 自愈定位配置」读取（B2 修订：否则全局配置被硬编码 True 架空）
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
        self._self_heal_count = 0  # 每用例节流计数（会随用例重置）
        # D3 观测：跨用例累计的自愈触发/成功计数（不随每用例重置）
        self._self_heal_attempts = 0
        self._self_heal_successes = 0

    def _inject_login_value(self, value, description):
        """编排凭据注入：把登录凭据自动填入登录类输入步骤（按步骤描述语义启发式匹配）。

        - 描述含「不存在/为空/锁定/验证码/新密码/新用户名/错误」的反向或特殊用例：不注入；
        - 描述含「用户名/账号」：注入账号；含「密码」：注入密码；其余输入步骤不动；
        - 仅在凭据存在时生效，绝不改变断言与非登录类输入。
        """
        cred = self.login_credentials or {}
        if not cred:
            return value
        desc = description or ''
        if any(k in desc for k in ('不存在', '为空', '锁定', '验证码', '新密码', '新用户名', '错误')):
            return value
        if '用户名' in desc or '账号' in desc:
            return cred.get('account') or value
        if '密码' in desc:
            return cred.get('password') or value
        return value

    # ---------- 共享登录态（storage_state） ----------
    # 背景：每条用例独立浏览器 context，登录用例之外的所有用例都没有登录态，
    # 业务页面被前端路由守卫弹回 /login，业务元素全部 0 匹配超时。
    _FRESH_CONTEXT_KEYWORDS = ('登录', '注册', '忘记密码', '验证码', '账号锁定', '密码重置')

    @classmethod
    def _case_needs_fresh_context(cls, case_data):
        """登录/注册类用例要在未登录的登录页上操作 → 用空白 context（不注入共享登录态）。"""
        text = case_data.get('name') or ''
        for s in (case_data.get('steps') or []):
            text += ' ' + (s.get('description') or '')
        return any(k in text for k in cls._FRESH_CONTEXT_KEYWORDS)

    def _launch_browser(self, p):
        """按 browser 配置启动 Playwright 浏览器（chrome/edge 带防检测参数）。"""
        if self.browser == 'firefox':
            return p.firefox.launch(headless=self.headless)
        elif self.browser == 'safari':
            return p.webkit.launch(headless=self.headless)
        else:  # chrome or edge
            return p.chromium.launch(
                headless=self.headless,
                args=['--disable-blink-features=AutomationControlled']
            )

    def _goto_base_url(self):
        """导航到项目 UI 基础 URL 并等待 SPA 渲染。

        成功返回 None；失败返回错误描述（调用方可据此触发重试）。
        """
        if not self.test_suite.project.ui_base_url:
            return None
        try:
            logger.info(f"正在导航到: {self.test_suite.project.ui_base_url}")
            is_linux = platform.system() == 'Linux'
            self.current_page.goto(self.test_suite.project.ui_base_url,
                                   wait_until='networkidle', timeout=30000)
            extra_wait = 3 if is_linux else 2
            time.sleep(extra_wait)
            logger.info(
                f"✓ 成功导航到: {self.test_suite.project.ui_base_url} (已等待页面加载完成，额外{extra_wait}秒)")
            return None
        except Exception as e:
            logger.info(f"✗ 导航失败: {str(e)}")
            return f"导航到基础URL失败: {str(e)}"

    def _extract_login_credentials_from_cases(self):
        """凭据兜底：注入凭据缺失时，从登录类用例的输入步骤提取账号/密码。"""
        cred = self.login_credentials or {}
        account = cred.get('account')
        password = cred.get('password')
        if account and password:
            return account, password
        for case_data in getattr(self, '_exec_cases_data', None) or []:
            if not self._case_needs_fresh_context(case_data):
                continue
            for s in (case_data.get('steps') or []):
                if (s.get('action_type') or '') != 'fill':
                    continue
                desc = s.get('description') or ''
                val = resolve_variables(s.get('input_value') or '')
                val = self._inject_login_value(val, desc)
                if (not account) and ('用户名' in desc or '账号' in desc):
                    account = val
                elif (not password) and ('密码' in desc):
                    password = val
        return account, password

    def _setup_login_state(self, p):
        """执行前程序化登录一次，保存 storage_state 供所有非登录类用例共享。

        返回 storage_state 文件路径；无法登录时返回 None（用例按未登录旧行为执行）。
        """
        account, password = self._extract_login_credentials_from_cases()
        if not account or not password:
            logger.info("⚠️ 未获得登录凭据，跳过共享登录态（用例按未登录执行）")
            return None
        base_url = getattr(self.test_suite.project, 'ui_base_url', '') or ''
        if not base_url:
            return None
        state_path = os.path.join(
            tempfile.gettempdir(), f'ui_exec_state_{self.execution.id}.json')
        browser = None
        try:
            browser = p.chromium.launch(
                headless=self.headless,
                args=['--disable-blink-features=AutomationControlled'])
            ctx = browser.new_context(viewport={'width': 1920, 'height': 1080},
                                      ignore_https_errors=True)
            page = ctx.new_page()
            page.goto(base_url, wait_until='networkidle', timeout=30000)
            page.wait_for_timeout(2000)  # 等前端路由守卫跳转登录页
            user_sel = ('input[placeholder*="用户名"], input[placeholder*="账号"], '
                        'input[name="username"], input[placeholder*="邮箱"]')
            pass_sel = 'input[type="password"]'
            page.locator(user_sel).first.fill(account, timeout=10000)
            page.locator(pass_sel).first.fill(password, timeout=10000)
            # 登录按钮：中文 UI 常为「登 录」（两字间有空格，如 Element Plus），
            # has-text 不做空白归一化匹配不上，须用正则允许任意空白
            btn = page.locator('button').filter(
                has_text=re.compile(r'登\s*录|log\s*in', re.IGNORECASE))
            if btn.count():
                btn.first.click(timeout=10000)
            else:
                page.locator('button[type="submit"]').first.click(timeout=10000)
            try:
                page.wait_for_url(lambda url: '/login' not in (url or ''), timeout=15000)
            except Exception:
                pass
            page.wait_for_timeout(2000)
            if '/login' in (page.url or ''):
                logger.info("✗ 共享登录失败：点击登录后仍在登录页")
                return None
            ctx.storage_state(path=state_path)
            logger.info("[executor v15] 已加载新修复：登录按钮正则匹配 + waitFor无定位器降级休眠 + 多元素切换可见优先")
            logger.info("[executor v15b] autoreload 触发探针（此行仅用于验证 runserver 是否加载最新代码）")
            logger.info(f"✓ 共享登录成功，storage_state 已保存: {state_path}")
            return state_path
        except Exception as exc:
            logger.info(f"✗ 共享登录异常（用例按未登录执行）: {str(exc)[:120]}")
            return None
        finally:
            if browser:
                try:
                    browser.close()
                except Exception:
                    pass

    def _notify_case_progress(self, done, total, case_name, status):
        """实时进度上报（安全包装：回调异常不影响执行）"""
        if not self.progress_callback:
            return
        try:
            self.progress_callback(done, total, case_name, status)
        except Exception as e:
            logger.warning(f"⚠ 进度回调异常: {e}")

    def create_execution_record(self):
        """创建测试执行记录"""
        self.execution = TestExecution.objects.create(
            project=self.test_suite.project,
            test_suite=self.test_suite,
            status='RUNNING',
            engine=self.engine,
            browser=self.browser,
            headless=self.headless,
            executed_by=self.executed_by,
            started_at=timezone.now()
        )
        return self.execution

    def update_execution_result(self, status, passed=0, failed=0, skipped=0, duration=0, error_msg=''):
        """更新执行结果"""
        self.execution.status = status
        self.execution.passed_cases = passed
        self.execution.failed_cases = failed
        self.execution.skipped_cases = skipped
        self.execution.total_cases = passed + failed + skipped
        self.execution.duration = duration
        self.execution.finished_at = timezone.now()
        self.execution.error_message = error_msg
        # D3 观测：自愈触发次数 / 成功率（跨用例累计，来自 _self_heal_attempts/_self_heal_successes）
        _sh_attempts = getattr(self, '_self_heal_attempts', 0)
        _sh_successes = getattr(self, '_self_heal_successes', 0)
        _sh_rate = round(_sh_successes / _sh_attempts * 100, 1) if _sh_attempts else 0.0
        self_heal_stats = {
            'enabled': bool(getattr(self, 'enable_self_heal', False)),
            'attempts': _sh_attempts,
            'successes': _sh_successes,
            'success_rate': _sh_rate,
        }
        self.execution.result_data = {
            'test_cases': self.results,
            'summary': {
                'total': self.execution.total_cases,
                'passed': passed,
                'failed': failed,
                'skipped': skipped,
                'pass_rate': round((passed / self.execution.total_cases * 100) if self.execution.total_cases > 0 else 0,
                                   2),
                'self_heal': self_heal_stats,
            },
            'self_heal': self_heal_stats,
        }
        self.execution.save()

        # 更新套件统计
        self.test_suite.passed_count = passed
        self.test_suite.failed_count = failed
        self.test_suite.execution_status = 'passed' if failed == 0 and passed > 0 else 'failed'
        self.test_suite.save()

    def get_test_cases(self):
        """获取测试套件中的所有测试用例"""
        suite_test_cases = self.test_suite.suite_test_cases.select_related('test_case').order_by('order')
        self.test_cases = [stc.test_case for stc in suite_test_cases]
        logger.info(f"从套件 '{self.test_suite.name}' 获取到 {len(self.test_cases)} 个测试用例")
        for i, tc in enumerate(self.test_cases, 1):
            logger.info(f"  {i}. {tc.name} (ID: {tc.id})")
        return self.test_cases

    def run(self):
        """执行测试套件"""
        logger.info("[TestExecutor] 初始化执行器...")
        try:
            # 设置环境变量，允许在后台线程中使用同步 ORM
            # 这对于 Playwright 执行是必需的
            os.environ['DJANGO_ALLOW_ASYNC_UNSAFE'] = 'true'

            # 关闭当前线程的数据库连接，避免线程间共享
            connection.close()
            logger.info("[TestExecutor] 数据库连接已重置")

            # 创建执行记录
            logger.info("[TestExecutor] 创建执行记录...")
            self.create_execution_record()
            logger.info(f"[TestExecutor] 执行记录已创建: ID={self.execution.id}")

            # 解析自愈 LLM 配置（若传入实例则跳过；否则按角色查找一次）
            if self.enable_self_heal:
                self._resolve_heal_config()

            # 获取测试用例
            logger.info("[TestExecutor] 获取测试用例...")
            self.get_test_cases()
            logger.info(f"[TestExecutor] 获取到 {len(self.test_cases)} 个测试用例")

            # 根据引擎选择执行方式
            logger.info(f"[TestExecutor] 使用引擎: {self.engine}")
            if self.engine == 'playwright':
                logger.info("[TestExecutor] 启动 Playwright 执行...")
                self.run_with_playwright()
            else:
                logger.info("[TestExecutor] 启动 Selenium 执行...")
                self.run_with_selenium()

            logger.info("[TestExecutor] 执行完成")

        except Exception as e:
            logger.info(f"[TestExecutor] 测试执行失败: {str(e)}")
            traceback.print_exc()
            if self.execution:
                logger.info("[TestExecutor] 更新执行结果为失败...")
                self.update_execution_result(
                    status='FAILED',
                    error_msg=f"执行失败: {str(e)}\n\n{traceback.format_exc()}"
                )
        finally:
            # 确保关闭数据库连接
            logger.info("[TestExecutor] 关闭数据库连接...")
            connection.close()
            logger.info("[TestExecutor] 执行器已退出")

    def run_with_playwright(self):
        """使用 Playwright 执行测试（同步版本）"""
        start_time = time.time()
        passed = 0
        failed = 0
        skipped = 0

        # 检查 Playwright 是否可用
        try:
            from playwright.sync_api import sync_playwright as test_import
        except ImportError as e:
            error_msg = (
                "Playwright 模块未正确安装或 Django 服务器未在虚拟环境中运行。\n\n"
                "请确保：\n"
                "1. 已在虚拟环境中安装: pip install playwright\n"
                "2. 已安装浏览器: playwright install\n"
                "3. Django 服务器在虚拟环境中运行\n\n"
                f"详细错误: {str(e)}"
            )
            logger.info(f"❌ {error_msg}")

            # 更新套件执行状态
            if self.execution:
                self.update_execution_result(
                    status='FAILED',
                    failed=len(self.test_cases),
                    error_msg=error_msg
                )

            # 更新所有用例状态为失败
            for test_case in self.test_cases:
                TestCaseExecution.objects.filter(
                    test_case=test_case,
                    test_suite=self.test_suite,
                    status='pending'
                ).update(
                    status='failed',
                    error_message=error_msg,
                    finished_at=timezone.now()
                )

            return

        # 预先获取所有测试用例的步骤数据，避免在Playwright上下文中访问ORM
        test_cases_data = []
        for test_case in self.test_cases:
            case_data = {
                'id': test_case.id,
                'name': test_case.name,
                'project_id': self.test_suite.project.id,
                'steps': []
            }

            # 获取步骤并预先加载所有相关数据
            steps = test_case.steps.select_related('element', 'element__locator_strategy').order_by('step_number')
            for step in steps:
                step_data = {
                    'id': step.id,
                    'step_number': step.step_number,
                    'action_type': step.action_type,
                    'description': step.description,
                    'input_value': step.input_value,
                    'key_value': getattr(step, 'key_value', '') or '',
                    'wait_time': step.wait_time,
                    'assert_type': step.assert_type,
                    'assert_value': step.assert_value,
                    'element': None
                }

                # 如果有元素，预先获取元素数据
                if step.element:
                    step_data['element'] = {
                        'id': step.element.id,
                        'name': step.element.name,
                        'locator_value': step.element.locator_value,
                        'locator_strategy': step.element.locator_strategy.name if step.element.locator_strategy else 'css',
                        'backup_locators': step.element.backup_locators or []
                    }

                case_data['steps'].append(step_data)

            test_cases_data.append(case_data)

        # 预先创建所有测试用例执行记录（不设置 started_at，等实际执行时再设置）
        case_executions = {}
        for case_data in test_cases_data:
            case_execution = TestCaseExecution.objects.create(
                test_case_id=case_data['id'],
                project_id=case_data['project_id'],
                test_suite=self.test_suite,
                execution_source='suite',
                status='pending',  # 初始状态为 pending
                engine=self.engine,
                browser=self.browser,
                headless=self.headless,
                created_by=self.executed_by
                # 注意：不设置 started_at，等用例实际开始执行时再设置
            )
            case_executions[case_data['id']] = case_execution

        # 初始化 Allure 报告生成器
        allure_generator = UIAllureReportGenerator(execution_id=self.execution.id)

        # 执行每个测试用例，为每个用例单独启动和关闭浏览器
        logger.info(f"准备执行 {len(test_cases_data)} 个测试用例")

        with sync_playwright() as p:
            # 共享登录态：执行前程序化登录一次（Playwright 引擎），登录/注册类用例除外
            self._exec_cases_data = test_cases_data
            login_state_path = self._setup_login_state(p) if self.engine == 'playwright' else None

            for i, case_data in enumerate(test_cases_data, 1):
                logger.info(f"\n{'=' * 60}")
                logger.info(f"正在执行第 {i}/{len(test_cases_data)} 个用例: {case_data['name']}")
                logger.info(f"{'=' * 60}")

                # 记录用例实际开始执行时间
                case_execution = case_executions[case_data['id']]
                case_execution.started_at = timezone.now()
                case_execution.status = 'running'
                case_execution.save()

                # 尝试循环：失败自动重试一次（编排 execution_config.retry_failed_once），
                # 重试通过标记 flaky（环境抖动，不计硬缺陷）；导航失败同属环境抖动，一并重试
                max_attempts = 2 if self.retry_failed_once else 1
                case_result = None
                attempts_used = 0
                for attempt in range(1, max_attempts + 1):
                    attempts_used = attempt
                    if attempt > 1:
                        logger.info(f"🔁 自动重试（第 {attempt}/{max_attempts} 次尝试）: {case_data['name']}")
                    browser = None
                    try:
                        browser = self._launch_browser(p)
                        logger.info("✓ 浏览器已启动")

                        # 配置上下文（User Agent 和 Viewport）
                        # 共享登录态：非登录类用例注入 storage_state，继承已登录 cookie
                        use_fresh_ctx = self._case_needs_fresh_context(case_data)
                        ctx_kwargs = {}
                        if login_state_path and not use_fresh_ctx:
                            ctx_kwargs['storage_state'] = login_state_path
                            logger.info("✓ 本用例注入共享登录态")
                        else:
                            logger.info("○ 本用例使用空白 context（登录类用例或无共享登录态）")
                        self.context = browser.new_context(
                            viewport={'width': 1920, 'height': 1080},
                            user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36',
                            ignore_https_errors=True,  # 忽略HTTPS证书错误
                            **ctx_kwargs
                        )
                        self.current_page = self.context.new_page()

                        # 导航到项目UI基础URL（FIX-1: Project 统一后无 base_url，读 ui_base_url）
                        nav_error = self._goto_base_url()
                        if nav_error:
                            case_result = {
                                'test_case_id': case_data['id'],
                                'test_case_name': case_data['name'],
                                'status': 'failed',
                                'steps': [],
                                'error': nav_error,
                                'start_time': datetime.now().isoformat(),
                                'end_time': datetime.now().isoformat(),
                                'screenshots': []
                            }
                            continue  # 进入下一次尝试（finally 会先关闭浏览器）

                        # 执行测试用例（不再传递page参数，使用self.current_page）
                        case_result = self.execute_test_case_playwright_no_db(case_data)

                    except Exception as e:
                        logger.info(f"✗ 用例执行出现异常: {str(e)}")
                        case_result = {
                            'test_case_id': case_data['id'],
                            'test_case_name': case_data['name'],
                            'status': 'failed',
                            'steps': [],
                            'error': f"用例执行异常: {str(e)}",
                            'start_time': datetime.now().isoformat(),
                            'end_time': datetime.now().isoformat(),
                            'screenshots': []
                        }
                    finally:
                        # 确保每次尝试后都关闭浏览器
                        try:
                            if browser:
                                browser.close()
                                logger.info("✓ 浏览器已关闭\n")
                        except Exception as e:
                            logger.debug("关闭浏览器时出错: %s", e)

                    if case_result.get('status') != 'failed':
                        break  # 通过/跳过：不再重试
                    if attempt >= max_attempts:
                        break  # 已用尽尝试次数

                # flaky 判定：非首次尝试通过 → 环境抖动
                case_result['attempts'] = attempts_used
                if attempts_used > 1 and case_result.get('status') == 'passed':
                    case_result['flaky'] = True
                    logger.info(f"⚠️ 首次失败、重试通过，标记 flaky: {case_data['name']}")

                self.results.append(case_result)
                logger.info(f"✓ 用例执行完成，状态: {case_result['status']}")

                # 写入 Allure 结果
                self._write_allure_case_result(allure_generator, case_result)

                # 立即更新该用例的执行记录（包含准确的执行时间）
                case_execution = case_executions[case_data['id']]
                case_execution.status = case_result['status']
                case_execution.finished_at = timezone.now()
                case_execution.execution_time = (
                            case_execution.finished_at - case_execution.started_at).total_seconds()
                case_execution.execution_logs = json.dumps(case_result['steps'], ensure_ascii=False)
                if case_result.get('flaky'):
                    case_execution.is_flaky = True
                if case_result['error']:
                    case_execution.error_message = case_result['error']
                if case_result.get('screenshots'):
                    case_execution.screenshots = case_result['screenshots']
                case_execution.save()

                logger.info(f"⏱️  执行时长: {case_execution.execution_time:.2f}秒")

                if case_result['status'] == 'passed':
                    passed += 1
                elif case_result['status'] == 'failed':
                    failed += 1
                else:
                    skipped += 1
                self._notify_case_progress(passed + failed + skipped, len(test_cases_data),
                                           case_data['name'], case_result['status'])

                # 用例间节奏控制（保护目标系统，编排 execution_config.case_interval_ms）
                if self.case_interval_ms and i < len(test_cases_data):
                    time.sleep(self.case_interval_ms / 1000)

        # 注意：每个用例的执行记录已在执行过程中实时更新，不需要在这里统一更新

        # 生成 Allure HTML 报告
        self._generate_allure_report(allure_generator)

        duration = time.time() - start_time
        status = 'SUCCESS' if failed == 0 else 'FAILED'
        self.update_execution_result(status, passed, failed, skipped, duration)

    def execute_test_case_playwright_no_db(self, case_data):
        """使用 Playwright 执行单个测试用例（不访问数据库）

        Args:
            case_data: 预先准备的用例数据字典，包含id, name, project_id, steps等
            
        Note:
            使用 self.current_page 作为当前活动页面，switchTab会更新这个实例变量
        """
        # 自愈节流按「每用例」复位（与设计文档一致：每用例自愈次数上限 max_self_heal）
        self._self_heal_count = 0
        result = {
            'test_case_id': case_data['id'],
            'test_case_name': case_data['name'],
            'status': 'passed',
            'steps': [],
            'error': None,
            'start_time': datetime.now().isoformat(),
            'screenshots': []
        }

        try:
            # 遍历预先准备好的步骤数据
            just_switched_tab = False  # 跟踪是否刚切换了标签页
            steps = case_data['steps']

            # 首元素预检：AI 生成的编排用例常臆造页面导航（引用不存在的菜单/按钮），
            # 逐步骤执行会把每个缺失元素拖满 15s 超时；预检只花 3s 就能定性「元素缺失」
            # 并跳过整条用例（第 17 轮实测：此类失败单条 18s → 约 3s）
            ps, psel, pok = self._preflight_first_element(self.current_page, steps)
            if not pok:
                ename = (ps.get('element') or {}).get('name', '?')
                result['status'] = 'failed'
                result['error'] = (f"[元素缺失] 首步元素 '{ename}' 3s 内未出现: {psel}"
                                   f"（预检跳过后续步骤，不逐个等待超时）")
                result['steps'].append({
                    'step_number': ps['step_number'],
                    'action_type': ps['action_type'],
                    'description': ps['description'],
                    'success': False,
                    'error': result['error'],
                    'preflight': True,
                })
                return result

            for step_data in steps:
                # 如果刚切换了标签页，传递这个信息
                step_data['_just_switched_tab'] = just_switched_tab
                just_switched_tab = False  # 重置标志

                step_result = self.execute_step_playwright(step_data)

                # Debug: Log which page we're using
                logger.info(f"📄 步骤 {step_data['step_number']} 执行完成")
                logger.info(f"   使用的page URL: {self.current_page.url}")
                # 页面正在导航时 title() 会抛 Execution context was destroyed，调试日志绝不能炸用例
                try:
                    logger.info(f"   使用的page 标题: {self.current_page.title()}")
                except Exception as _page_state_err:
                    logger.info(f"   页面状态读取失败（可能正在导航）: {_page_state_err}")

                result['steps'].append(step_result)

                # 显式更新self.current_page，确保引用正确
                if step_result.get('switched_page'):
                    self.current_page = step_result['switched_page']
                    logger.info(f"🔄 页面切换确认: {self.current_page.title()}")
                    logger.info(f"   当前页面URL: {self.current_page.url}")
                    logger.info(f"   Page ID: {id(self.current_page)}")
                    del step_result['switched_page']
                    just_switched_tab = True

                # 步骤执行完后添加短暂延迟，确保页面状态稳定
                # 特别是点击操作后，可能触发动画、下拉框展开等
                if step_result['success'] and step_data['action_type'] in ['click', 'fill', 'hover']:
                    # 点击操作后等待更长时间（下拉框展开动画）
                    if step_data['action_type'] == 'click':
                        self.current_page.wait_for_timeout(800)  # 等待800ms，确保下拉框完全展开
                    else:
                        self.current_page.wait_for_timeout(300)  # 其他操作等待300ms

                # 如果步骤失败，捕获失败截图
                if not step_result['success']:
                    result['status'] = 'failed'
                    # 使用step的error信息作为case的error
                    result['error'] = step_result.get('error', f"步骤 {step_data['step_number']} 执行失败")

                    # 捕获失败截图（改进版）
                    try:
                        # 增加超时设置，避免截图等待时间过长
                        logger.info(f"🔍 开始捕获失败截图 (步骤 {step_data['step_number']})...")
                        logger.info(f"   当前page对象URL: {self.current_page.url}")
                        logger.info(f"   当前page对象标题: {self.current_page.title()}")
                        screenshot_bytes = self.current_page.screenshot(timeout=5000)  # 5秒超时
                        logger.info(f"   截图字节大小: {len(screenshot_bytes)} bytes")

                        screenshot_base64 = base64.b64encode(screenshot_bytes).decode('utf-8')
                        logger.info(f"   Base64 编码大小: {len(screenshot_base64)} characters")

                        # 验证 base64 编码是否有效
                        if len(screenshot_base64) < 100:
                            raise Exception(f"Base64 编码异常短 ({len(screenshot_base64)} chars)，可能截图失败")

                        screenshot_url = f'data:image/png;base64,{screenshot_base64}'
                        result['screenshots'].append({
                            'url': screenshot_url,
                            'description': f'步骤 {step_data["step_number"]} 失败截图: {step_data.get("description", "")}',
                            'step_number': step_data['step_number'],
                            'timestamp': datetime.now().isoformat()
                        })
                        logger.info(f"✓ 失败截图已捕获 (步骤 {step_data['step_number']})")
                        logger.info(f"   截图 URL 长度: {len(screenshot_url)} characters")
                    except Exception as screenshot_error:
                        error_msg = f"捕获失败截图失败: {str(screenshot_error)}"
                        logger.info(f"⚠️  {error_msg}")
                        logger.info(f"   详细错误:\n{traceback.format_exc()}")
                        # 记录截图失败的详细信息到结果中
                        result['screenshots'].append({
                            'url': None,
                            'description': f'步骤 {step_data["step_number"]} 截图失败: {str(screenshot_error)}',
                            'step_number': step_data['step_number'],
                            'timestamp': datetime.now().isoformat(),
                            'error': str(screenshot_error)
                        })

                    break

        except Exception as e:
            result['status'] = 'failed'
            result['error'] = str(e)

            # 捕获异常截图（改进版）
            try:
                # 增加超时设置，避免截图等待时间过长
                logger.info("🔍 开始捕获异常截图...")
                screenshot_bytes = self.current_page.screenshot(timeout=5000)  # 5秒超时
                logger.info(f"   截图字节大小: {len(screenshot_bytes)} bytes")

                screenshot_base64 = base64.b64encode(screenshot_bytes).decode('utf-8')
                logger.info(f"   Base64 编码大小: {len(screenshot_base64)} characters")

                # 验证 base64 编码是否有效
                if len(screenshot_base64) < 100:
                    raise Exception(f"Base64 编码异常短 ({len(screenshot_base64)} chars)，可能截图失败")

                screenshot_url = f'data:image/png;base64,{screenshot_base64}'
                result['screenshots'].append({
                    'url': screenshot_url,
                    'description': f'异常截图: {str(e)}',
                    'step_number': None,
                    'timestamp': datetime.now().isoformat()
                })
                logger.info("✓ 异常截图已捕获")
                logger.info(f"   截图 URL 长度: {len(screenshot_url)} characters")
            except Exception as screenshot_error:
                error_msg = f"捕获异常截图失败: {str(screenshot_error)}"
                logger.info(f"⚠️  {error_msg}")
                logger.info(f"   详细错误:\n{traceback.format_exc()}")
                # 记录截图失败的详细信息到结果中
                result['screenshots'].append({
                    'url': None,
                    'description': f'异常截图失败: {str(screenshot_error)}',
                    'step_number': None,
                    'timestamp': datetime.now().isoformat(),
                    'error': str(screenshot_error)
                })

        result['end_time'] = datetime.now().isoformat()
        return result

    def execute_test_case_playwright(self, page, case_data):
        self.current_page = page
        """使用 Playwright 执行单个测试用例（同步版本） - 已弃用，保留用于向后兼容

        Args:
            page: Playwright page对象
            case_data: 预先准备的用例数据字典，包含id, name, project_id, steps等
        """
        result = {
            'test_case_id': case_data['id'],
            'test_case_name': case_data['name'],
            'status': 'passed',
            'steps': [],
            'error': None,
            'start_time': datetime.now().isoformat(),
            'screenshots': []
        }

        # 创建用例执行记录
        case_execution = TestCaseExecution.objects.create(
            test_case_id=case_data['id'],
            project_id=case_data['project_id'],
            status='running',
            browser=self.browser,
            created_by=self.executed_by,
            started_at=timezone.now()
        )

        try:
            # 遍历预先准备好的步骤数据
            for step_data in case_data['steps']:
                step_result = self.execute_step_playwright(step_data)
                result['steps'].append(step_result)

                if not step_result['success']:
                    result['status'] = 'failed'
                    # 使用step的error信息作为case的error
                    result['error'] = step_result.get('error', f"步骤 {step_data['step_number']} 执行失败")
                    break

            # 更新用例执行记录
            case_execution.status = result['status']
            case_execution.finished_at = timezone.now()
            case_execution.execution_time = (case_execution.finished_at - case_execution.started_at).total_seconds()
            case_execution.execution_logs = json.dumps(result['steps'], ensure_ascii=False)
            if result['error']:
                case_execution.error_message = result['error']
            case_execution.save()

        except Exception as e:
            result['status'] = 'failed'
            result['error'] = str(e)

            case_execution.status = 'error'
            case_execution.error_message = str(e)
            case_execution.finished_at = timezone.now()
            case_execution.save()

        result['end_time'] = datetime.now().isoformat()
        return result

    def _pw_locator(self, strategy, value):
        """构造 Playwright 定位器（覆盖全部策略，用于候选计数）。"""
        s = (strategy or 'css').lower()
        p = self.current_page
        if s == 'id':
            return p.locator(f'#{value}')
        if s in ('css', 'css selector'):
            return p.locator(value)
        if s == 'xpath':
            return p.locator(f'xpath={value}')
        if s == 'text':
            return p.get_by_text(value)
        if s == 'name':
            return p.locator(f'[name="{value}"]')
        if s == 'placeholder':
            return p.get_by_placeholder(value)
        if s == 'role':
            return p.get_by_role(value)
        if s == 'label':
            return p.get_by_label(value)
        if s == 'title':
            return p.get_by_title(value)
        if s == 'test-id':
            return p.get_by_test_id(value)
        return p.locator(value)

    def _resolve_candidate_playwright(self, strategy, value, backups):
        """按候选链解析最佳定位器（仅回退到本方法可执行的策略）。"""
        from .locator_candidates import choose_locator
        supported = {'css', 'css selector', 'xpath', 'id', 'name', 'text'}

        def count_fn(s, v):
            try:
                return self._pw_locator(s, v).count()
            except Exception:
                return 0

        filtered = [b for b in (backups or [])
                    if (b.get('strategy') or 'css').lower() in supported]
        return choose_locator(strategy, value, filtered, count_fn)

    def _resolve_candidate_selenium(self, driver, strategy, value, backups):
        """按候选定位链解析最佳定位器（Selenium）。"""
        from .locator_candidates import choose_locator

        def count_fn(s, v):
            try:
                by, val = self._get_locator(s, v)
                return len(driver.find_elements(by, val))
            except Exception:
                return 0

        return choose_locator(strategy, value, backups, count_fn)

    # ----- 动态自愈定位（P0）-----
    # D6-④：_resolve_heal_config / _can_self_heal / 自愈包装 / D2 回写已上移
    # SelfHealMixin（apps/ui_automation/self_heal.py），本类通过继承获得同名方法。

    def _by_for_strategy(self, strategy):
        mapping = {
            'css': By.CSS_SELECTOR, 'css selector': By.CSS_SELECTOR,
            'xpath': By.XPATH, 'id': By.ID, 'name': By.NAME,
            'class': By.CLASS_NAME, 'class name': By.CLASS_NAME,
            'tag': By.TAG_NAME, 'tag name': By.TAG_NAME,
            'link text': By.LINK_TEXT, 'partial link text': By.PARTIAL_LINK_TEXT,
        }
        return mapping.get((strategy or 'css').lower(), By.CSS_SELECTOR)

    def _pw_selector_for(self, strategy, value):
        """根据策略把 (strategy, value) 还原成 Playwright 选择器字符串。"""
        s = (strategy or 'css').lower()
        if s in ('css', 'css selector'):
            return value
        if s == 'xpath':
            return f'xpath={value}'
        if s == 'id':
            return f'#{value}'
        if s == 'name':
            return f'[name="{value}"]'
        if s == 'text':
            return f'text={value} >> nth=0'
        return value

    @staticmethod
    def _is_locator_error(exc):
        """判断异常是否由「定位失败/超时/不可见」引起（这些值适合触发自愈重定位）。

        刻意排除页面级崩溃/导航超时（navigat/page crash/context destroyed 等）：
        那种情况下页面已变化，自愈在失效页面上盲选风险高，应交给上层超时处理。
        """
        msg = str(exc).lower()
        if any(k in msg for k in (
            'navigat', 'page crash', 'context destroyed', 'target closed',
            'connection refused', 'session deleted',
        )):
            return False
        return any(k in msg for k in (
            'timeout', 'not found', 'not visible', 'no element',
            'strict mode', 'locator', 'element is not visible', 'element is not stable',
            'element was destroyed', 'unable to locate',
        ))

    def _candidate_diagnosis(self, element, resolved_strategy, resolved_value):
        """失败时输出每个候选定位器的实时匹配数，便于定位为什么找不到元素。"""
        try:
            if not element:
                return ''
            backups = element.get('backup_locators') or []
            primary = (element.get('locator_strategy', 'css'), element.get('locator_value', ''))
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
                    n = self._pw_locator(s, v).count()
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
    def _preflight_first_element(self, page, steps):
        """首元素预检：用例前两步内第一个带元素的步骤，检查其定位器是否 attached。

        AI 生成的编排用例常臆造页面导航（引用不存在的菜单/按钮），逐步骤执行
        会把每个缺失元素拖满 15s 超时；预检快速定性「元素缺失」并跳过整条用例
        （第 17 轮实测：此类失败单条耗时 18s → 约 3s）。

        第 19 轮修正：预检发生在步骤执行之前，若前两步含 [自动导航]（生成侧
        页面状态机插入的页面跳转），首个元素步骤的可见性依赖导航先执行——
        此刻页面还在 base 页，预检必然误杀（R19 实测：台账重置用例被跳过，
        导航步骤从未执行）。含 [自动导航] 的用例直接放行，交由正常执行流程。

        Returns:
            (step_data, selector, ok)：无带元素的前两步时 ok=True 放行。
        """
        if any('[自动导航]' in (s.get('description') or '') for s in steps[:2]):
            return None, '', True
        for step_data in steps[:2]:
            element = step_data.get('element')
            if not element:
                continue
            locator_value = element['locator_value']
            locator_strategy = element['locator_strategy'].lower()
            strategy, value = locator_strategy, locator_value
            backups = element.get('backup_locators') or []
            if backups:
                try:
                    strategy, value = self._resolve_candidate_playwright(
                        locator_strategy, locator_value, backups)
                except Exception:
                    pass
            selector = self._pw_selector_for(strategy, value)
            try:
                page.locator(selector).first.wait_for(state='attached', timeout=3000)
                return step_data, selector, True
            except Exception:
                logger.info(
                    f"  ⚠ 元素预检：'{element.get('name', '?')}' 3s 内未出现"
                    f"（{selector}），跳过整条用例")
                return step_data, selector, False
        return None, '', True

    def execute_step_playwright(self, step_data):
        """使用 Playwright 执行单个步骤（同步版本）

        Args:
            step_data: 预先准备的步骤数据字典
            
        Note:
            使用 self.current_page 作为当前活动页面
        """
        start_time = time.time()

        step_result = {
            'step_number': step_data['step_number'],
            'action_type': step_data['action_type'],
            'description': step_data['description'],
            'success': False,
            'error': None
        }

        try:
            # 获取元素定位器
            if step_data['element']:
                element = step_data['element']
                locator_value = element['locator_value']
                locator_strategy = element['locator_strategy'].lower()
                element_name = element.get('name', '未知元素')

                # 候选定位链回退：主定位器未精确命中时，依次尝试 backup_locators
                backups = element.get('backup_locators') or []
                if backups:
                    try:
                        locator_strategy, locator_value = self._resolve_candidate_playwright(
                            locator_strategy, locator_value, backups)
                    except Exception:
                        pass

                # 根据定位策略构造 Playwright 选择器
                if locator_strategy in ['css', 'css selector']:
                    selector = locator_value
                elif locator_strategy == 'xpath':
                    selector = f'xpath={locator_value}'
                elif locator_strategy == 'id':
                    selector = f'#{locator_value}'
                elif locator_strategy == 'name':
                    selector = f'[name="{locator_value}"]'
                elif locator_strategy == 'text':
                    # 文本定位器可能同时命中容器与子节点（如 EP 按钮里的 <span>），
                    # 追加 nth=0 取第一个匹配，避免 strict-mode 冲突
                    selector = f'text={locator_value} >> nth=0'
                else:
                    selector = locator_value

                # 多元素匹配兜底：页面存在隐藏实例（重复的分页组件/弹窗模板等）时，
                # 第一个匹配可能永远不可交互而超时；命中多个时优先切到可见元素
                if selector and ('>>' not in selector):
                    try:
                        if self.current_page.locator(selector).count() > 1:
                            vis_sel = f'{selector} >> visible=true'
                            if self.current_page.locator(vis_sel).count() >= 1:
                                logger.info(f"  ✓ 多元素匹配({self.current_page.locator(selector).count()})，切换到可见元素")
                                selector = vis_sel
                    except Exception:
                        pass

                # 根据操作类型执行动作
                if step_data['action_type'] == 'click':
                    # 检测是否是原生HTML select的option元素
                    is_native_sel = is_native_select_option(locator_value)

                    if is_native_sel:
                        logger.info("[Playwright-调试] 检测到原生HTML select元素，使用select_option方法...")

                        option_value = extract_select_option_value(locator_value)
                        select_locator_value = build_select_locator_value(locator_value)

                        logger.info(f"[Playwright-调试] Select定位器: {select_locator_value}, Option值: {option_value}")

                        try:
                            if locator_strategy.lower() == 'xpath':
                                select_locator_value = build_select_locator_value_xpath(locator_value)
                                select_locator = self.current_page.locator(f"xpath={select_locator_value}")
                            else:
                                select_locator = self.current_page.locator(select_locator_value)

                            select_locator.select_option(value=option_value, timeout=step_data['wait_time'])

                            execution_time = round(time.time() - start_time, 2)
                            step_result['success'] = True
                            logger.info("✓ 选择下拉框选项成功 (select_option方法)")
                            native_select_handled = True
                        except Exception as e:
                            logger.info(f"✗ select_option失败: {e}")
                            native_select_handled = False
                    else:
                        native_select_handled = False

                    # 只有当原生select处理失败或不是原生select时，才继续后续逻辑
                    if not native_select_handled:
                        # 检测是否是下拉框选项（需要特殊处理）
                        is_dropdown = is_dropdown_option_playwright(locator_value, locator_strategy)
                        is_select_trig = is_el_select_trigger(locator_value)

                        if is_select_trig:
                            # el-select 容器：需要点击内部的真正触发器

                            # Playwright 专属语法（:has-text / >>）原生 querySelector
                            # 不认，改用 locator API 直接点容器中心触发展开
                            if ('>>' in locator_value) or (':has-text' in locator_value):
                                self.current_page.locator(locator_value).first.click(
                                    timeout=max(step_data['wait_time'], 15000))
                                self.current_page.wait_for_timeout(800)  # 等待下拉框展开
                                step_result['success'] = True
                            # 使用 JavaScript 查找并点击内部的可点击元素
                            elif locator_strategy.lower() == 'xpath':
                                js_code = f"""
                                    (() => {{
                                        const xpath = {repr(locator_value)};
                                        const result = document.evaluate(xpath, document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null);
                                        const selectEl = result.singleNodeValue;

                                        if (!selectEl) return {{ success: false, error: '未找到 el-select 容器' }};

                                        // 查找内部的触发器（按优先级）
                                        let trigger = selectEl.querySelector('.el-select__wrapper') ||
                                                     selectEl.querySelector('input') ||
                                                     selectEl.querySelector('.el-input__inner');

                                        if (trigger) {{
                                            trigger.click();
                                            return {{ success: true, method: 'inner-trigger', element: trigger.className }};
                                        }} else {{
                                            // 如果找不到内部触发器，直接点击容器
                                            selectEl.click();
                                            return {{ success: true, method: 'container', element: selectEl.className }};
                                        }}
                                    }})()
                                """
                            else:
                                js_code = f"""
                                    (() => {{
                                        const selectEl = document.querySelector({repr(locator_value)});

                                        if (!selectEl) return {{ success: false, error: '未找到 el-select 容器' }};

                                        let trigger = selectEl.querySelector('.el-select__wrapper') ||
                                                     selectEl.querySelector('input') ||
                                                     selectEl.querySelector('.el-input__inner');

                                        if (trigger) {{
                                            trigger.click();
                                            return {{ success: true, method: 'inner-trigger', element: trigger.className }};
                                        }} else {{
                                            selectEl.click();
                                            return {{ success: true, method: 'container', element: selectEl.className }};
                                        }}
                                    }})()
                                """

                            js_result = self.current_page.evaluate(js_code)

                            if js_result.get('success'):
                                self.current_page.wait_for_timeout(800)  # 等待下拉框展开
                                step_result['success'] = True
                            else:
                                step_result['error'] = f"✗ 下拉框触发器点击失败: {js_result.get('error')}"

                        elif is_dropdown:
                            # 下拉框选项：使用 Playwright 原生方法（更可靠）
                            # 之前使用 JS click() 可能无法触发 Element Plus 的事件监听
                            self.current_page.wait_for_timeout(800)  # 等待下拉框展开

                            logger.info(f"[Playwright-调试] 下拉框选项处理: {locator_strategy}={locator_value}")

                            # 构造基础定位器（移除 Playwright 特有的伪类，因为我们要手动遍历）
                            base_locator_value = locator_value.replace(' >> visible=true', '')

                            try:
                                if locator_strategy.lower() == 'xpath':
                                    if not base_locator_value.startswith('xpath='):
                                        candidates = self.current_page.locator(f"xpath={base_locator_value}")
                                    else:
                                        candidates = self.current_page.locator(base_locator_value)
                                elif locator_strategy.lower() in ['css', 'css selector']:
                                    candidates = self.current_page.locator(base_locator_value)
                                else:
                                    # 其他策略暂按 CSS 处理
                                    candidates = self.current_page.locator(base_locator_value)

                                # 获取匹配元素数量
                                count = candidates.count()
                                logger.info(f"[Playwright-调试] 找到 {count} 个匹配元素")

                                found_visible = False
                                last_error = None

                                for i in range(count):
                                    try:
                                        candidate = candidates.nth(i)
                                        if candidate.is_visible():
                                            logger.info(f"[Playwright-调试] 第 {i} 个元素可见，尝试点击...")
                                            # 使用 Playwright 的 click，它会触发完整的鼠标事件链
                                            candidate.click(timeout=2000)
                                            found_visible = True
                                            step_result['success'] = True
                                            logger.info("[Playwright-调试] 点击成功")
                                            break
                                    except Exception as e:
                                        logger.info(f"[Playwright-调试] 点击第 {i} 个元素失败: {e}")
                                        last_error = e

                                if not found_visible:
                                    error_msg = f"未找到可见的下拉框选项 (匹配到 {count} 个元素)"
                                    if last_error:
                                        error_msg += f", 最后一次错误: {str(last_error)}"
                                    step_result['error'] = error_msg
                                    step_result['success'] = False

                            except Exception as e:
                                step_result['error'] = f"下拉框选项处理异常: {str(e)}"
                                step_result['success'] = False

                            # 检查并关闭多选下拉框（如果还在显示）
                            if step_result['success']:
                                try:
                                    if self.current_page.locator('.el-select-dropdown').first.is_visible():
                                        # 点击空白处关闭
                                        self.current_page.click('body', position={'x': 10, 'y': 10}, timeout=3000)
                                        self.current_page.wait_for_timeout(500)
                                except Exception as e:
                                    logger.debug("点击空白处关闭菜单失败: %s", e)

                            # 已移除调试面板代码
                        else:
                            # 普通元素：正常点击
                            # 如果刚切换了标签页，增加超时时间并滚动到元素
                            if step_data.get('_just_switched_tab'):
                                logger.info("  ⚠️  刚切换标签页，增加元素等待时间和滚动")

                                # 关键修复：确保页面保持在前台！
                                self.current_page.bring_to_front()
                                logger.info("  ✓ 页面已置于前台")

                                # 先尝试滚动到元素（确保元素在视口内）
                                try:
                                    self.current_page.locator(selector).scroll_into_view_if_needed(timeout=5000)
                                    logger.info("  ✓ 元素已滚动到视口")
                                except Exception as e:
                                    logger.info(f"  ⚠️  滚动失败: {str(e)[:50]}")

                                # 使用更长的超时时间（至少10秒）
                                extended_timeout = max(step_data['wait_time'], 10000)
                            else:
                                # wait_time 是步骤间等待毫秒数（默认1000），不是元素查找超时；
                                # SPA 页面渲染常超 1 秒，超时过短会导致误报「0 个匹配」
                                extended_timeout = max(step_data['wait_time'], 15000)
                            # 动态自愈定位（P0）：点击定位失败则交由 LLM 兜底重定位一次（只改定位，不动断言）
                            try:
                                self.current_page.click(selector, timeout=extended_timeout)
                            except Exception as e:
                                clicked = False
                                if self._can_self_heal() and self._is_locator_error(e):
                                    healed = self._heal_via_llm(
                                        self.current_page, element_name, 'click', locator_strategy, locator_value, backups,
                                        element_ref=(step_data.get('element') or {}).get('id'))
                                    if healed:
                                        locator_strategy, locator_value = healed
                                        selector = self._pw_selector_for(locator_strategy, locator_value)
                                        self.current_page.click(selector, timeout=extended_timeout)
                                        clicked = True
                                if not clicked and not self._is_locator_error(e):
                                    # 元素已找到但 actionability 不通过（被覆盖层遮挡、
                                    # tags-view 等持续动画导致 stable 检查超时）：
                                    # 元素可见时用 JS 直接触发 DOM click（Vue @click 可感知）
                                    try:
                                        loc_first = self.current_page.locator(selector).first
                                        if loc_first.is_visible():
                                            loc_first.evaluate('el => el.click()')
                                            logger.info(
                                                "  ✓ Playwright 点击被拦截（遮挡/动画），已用 JS click 兜底: %s",
                                                selector[:60])
                                            clicked = True
                                    except Exception:
                                        pass
                                if not clicked:
                                    raise
                            step_result['success'] = True

                elif step_data['action_type'] == 'fill':
                    # 解析输入值中的变量表达式
                    resolved_value = resolve_variables(step_data['input_value'])
                    # 编排凭据注入：登录类输入步骤用真实凭据替换占位值
                    resolved_value = self._inject_login_value(resolved_value, step_data.get('description'))

                    # 如果刚切换了标签页，增加超时时间
                    if step_data.get('_just_switched_tab'):
                        # 确保页面保持在前台
                        self.current_page.bring_to_front()
                        fill_timeout = max(step_data['wait_time'], 10000)
                    else:
                        # 同 click：wait_time 不是查找超时，抬到至少 15 秒
                        fill_timeout = max(step_data['wait_time'], 15000)
                    # 动态自愈定位（P0）：定位失败则交由 LLM 兜底重定位一次（只改定位，不动断言）
                    try:
                        self.current_page.fill(selector, resolved_value, timeout=fill_timeout)
                    except Exception as e:
                        retried = False
                        # 特殊输入类型兜底：Element Plus 新版分页跳转框是
                        # input[type=number]，Playwright fill() 直接拒绝键入
                        # （"Cannot type text into input[type=number]"），
                        # 改用 JS 设值并派发 input/change 事件（Vue v-model 可感知）
                        if 'Cannot type text into input' in str(e):
                            try:
                                self.current_page.locator(selector).first.evaluate(
                                    """(el, v) => { el.value = v; """
                                    """el.dispatchEvent(new Event('input', {bubbles: true})); """
                                    """el.dispatchEvent(new Event('change', {bubbles: true})); }""",
                                    resolved_value)
                                logger.info(
                                    f"  ✓ fill 不支持该输入类型（number 等），已用 JS 设值兜底: {selector[:60]}")
                                retried = True
                            except Exception:
                                pass
                        # 多元素兜底：首个匹配可能是隐藏实例（重复分页/弹窗模板），
                        # 操作前的 count 检查可能只看到 1 个，等待期间其余实例才挂载；
                        # 超时后改用可见版 selector 重试一次
                        if not retried and selector and ('>>' not in selector):
                            try:
                                vis_sel = f'{selector} >> visible=true'
                                if self.current_page.locator(vis_sel).count() >= 1:
                                    logger.info(f"  ✓ 首个匹配不可交互，改用可见元素重试: {vis_sel}")
                                    self.current_page.fill(vis_sel, resolved_value, timeout=fill_timeout)
                                    retried = True
                            except Exception:
                                pass
                        if not retried and self._can_self_heal() and self._is_locator_error(e):
                            healed = self._heal_via_llm(
                                self.current_page, element_name, 'input', locator_strategy, locator_value, backups,
                                element_ref=(step_data.get('element') or {}).get('id'))
                            if healed:
                                locator_strategy, locator_value = healed
                                selector = self._pw_selector_for(locator_strategy, locator_value)
                                self.current_page.fill(selector, resolved_value, timeout=fill_timeout)
                            else:
                                raise
                        elif not retried:
                            raise

                    step_result['success'] = True
                    # 记录解析后的值（用于调试）
                    if resolved_value != step_data['input_value']:
                        step_result['resolved_value'] = resolved_value
                        logger.info(f"  ✓ 变量解析: {step_data['input_value']} -> {resolved_value}")


                elif step_data['action_type'] == 'keyPress':
                    key_value = normalize_key_value(step_data.get('key_value'))
                    self.current_page.press(selector, key_value, timeout=step_data['wait_time'])
                    step_result['result'] = key_value
                    step_result['success'] = True

                elif step_data['action_type'] == 'getText':
                    text = self.current_page.text_content(selector, timeout=step_data['wait_time'])
                    step_result['result'] = text
                    step_result['success'] = True

                elif step_data['action_type'] == 'waitFor':
                    if not selector:
                        # 纯等待步骤：AI 生成的「等待页面加载完成/等待几秒」没有定位器，
                        # 无条件 wait_for_selector 必然失败，降级为有限休眠
                        self.current_page.wait_for_timeout(
                            min(max(step_data.get('wait_time') or 0, 3000), 15000))
                        step_result['success'] = True
                    else:
                        is_dropdown_wait = is_dropdown_option_playwright(locator_value, locator_strategy)

                        if is_dropdown_wait:
                            # 对于下拉框选项，只等待元素在DOM中（attached），不要求可见
                            self.current_page.wait_for_selector(selector, state='attached', timeout=step_data['wait_time'])
                        else:
                            # 普通元素：等待可见
                            self.current_page.wait_for_selector(selector, timeout=step_data['wait_time'])

                        step_result['success'] = True

                elif step_data['action_type'] == 'hover':
                    self.current_page.hover(selector, timeout=step_data['wait_time'])
                    step_result['success'] = True

                elif step_data['action_type'] == 'scroll':
                    self.current_page.locator(selector).scroll_into_view_if_needed()
                    step_result['success'] = True

                elif step_data['action_type'] == 'screenshot':
                    screenshot_path = f'screenshots/step_{step_data["step_number"]}.png'
                    self.current_page.screenshot(path=screenshot_path)
                    step_result['screenshot'] = screenshot_path
                    step_result['success'] = True

                elif step_data['action_type'] == 'assert':
                    # 解析断言值中的变量
                    resolved_assert_value = resolve_variables(step_data['assert_value'])
                    if resolved_assert_value != step_data['assert_value']:
                        logger.info(f"  ✓ 断言变量解析: {step_data['assert_value']} -> {resolved_assert_value}")

                    assert_type = step_data['assert_type']
                    # —— 页面级断言：无需绑定元素 ——
                    if assert_type == 'urlContains':
                        # URL 或页面标题包含期望值（AI 描述常给中文功能名，
                        # 如「验证跳转至合同中心」→ 标题含「合同中心」；
                        # 英文路径则匹配 URL），任一命中即通过
                        actual_url = self.current_page.url
                        try:
                            actual_title = self.current_page.title() or ''
                        except Exception:
                            actual_title = ''
                        if resolved_assert_value in actual_url or resolved_assert_value in actual_title:
                            step_result['success'] = True
                        else:
                            step_result['error'] = format_assert_failure(
                                'urlContains', resolved_assert_value,
                                f'{actual_url} / {actual_title}',
                                original_value=step_data['assert_value'])
                    elif assert_type == 'pageContains':
                        body_text = self.current_page.inner_text('body')
                        if resolved_assert_value in body_text:
                            step_result['success'] = True
                        else:
                            step_result['error'] = format_assert_failure(
                                'pageContains', resolved_assert_value, body_text[:120],
                                original_value=step_data['assert_value'])
                    elif assert_type == 'notExists':
                        count = self.current_page.locator(selector).count() if selector else 0
                        step_result['success'] = count == 0
                        if count > 0:
                            step_result['error'] = format_assert_failure(
                                'notExists', element_name, element_name=element_name)
                    elif assert_type in ('textContains', 'textEquals') and not selector:
                        # 元素级文本断言但未绑定元素：给明确错误而非 Playwright 内部异常
                        step_result['error'] = (
                            '✗ 断言步骤未绑定元素：请在元素库绑定元素，'
                            '或改用页面级断言（urlContains / pageContains）')
                    # —— 元素级断言 ——
                    elif assert_type == 'textContains':
                        text = self.current_page.text_content(selector, timeout=step_data['wait_time'])
                        if resolved_assert_value in text:
                            step_result['success'] = True
                        else:
                            step_result['error'] = format_assert_failure(
                                'textContains', resolved_assert_value, text,
                                original_value=step_data['assert_value'])
                    elif assert_type == 'textEquals':
                        text = self.current_page.text_content(selector, timeout=step_data['wait_time'])
                        if text == resolved_assert_value:
                            step_result['success'] = True
                        else:
                            step_result['error'] = format_assert_failure(
                                'textEquals', resolved_assert_value, text,
                                original_value=step_data['assert_value'])
                    elif assert_type == 'isVisible':
                        is_visible = self.current_page.is_visible(selector)
                        step_result['success'] = is_visible
                        if not is_visible:
                            step_result['error'] = format_assert_failure(
                                'isVisible', element_name, element_name=element_name)
                    elif assert_type == 'exists':
                        count = self.current_page.locator(selector).count()
                        step_result['success'] = count > 0
                        if count == 0:
                            step_result['error'] = format_assert_failure(
                                'exists', element_name, element_name=element_name)

                elif step_data['action_type'] == 'clearStorage':
                    self.current_page.context.clear_cookies()
                    self.current_page.evaluate(
                        "window.localStorage.clear(); window.sessionStorage.clear();")
                    step_result['success'] = True
                    logger.info('  ✓ 已清除 cookie 与本地/会话存储')

                elif step_data['action_type'] == 'wait':
                    wait_ms = int(step_data.get('wait_time') or 0)
                    if wait_ms > 30000:
                        logger.info(f'  ⚠ 等待时长 {wait_ms}ms 超过 30s 上限，已截断为 30000ms')
                        wait_ms = 30000
                    self.current_page.wait_for_timeout(wait_ms)
                    step_result['success'] = True

                elif step_data['action_type'] == 'switchTab':
                    # 切换标签页 - 同步版本

                    # 获取超时时间
                    # 强制使用至少5秒的超时时间，确保有足够时间等待新标签页打开
                    user_wait = step_data.get('wait_time', 0) or 0
                    if user_wait > 0:
                        timeout = max(user_wait / 1000, 5.0)
                    else:
                        timeout = 5.0

                    logger.info(f"🔄 开始执行切换标签页 (超时: {timeout}s)...")
                    start_wait = time.time()
                    current_page = self.current_page
                    target_index = -1

                    # 轮询等待新标签页
                    # 轮询等待新标签页
                    while True:
                        pages = self.current_page.context.pages
                        target_index = -1  # 默认切换到最新标签页
                        should_switch = False

                        # 调试日志：打印当前页面状态
                        logger.info(f"  [Debug] 当前页面列表 (数量: {len(pages)}):")
                        for idx, p in enumerate(pages):
                            is_current = " (Current)" if p == current_page else ""
                            try:
                                logger.info(f"    {idx}: {p.url} - {p.title()}{is_current}")
                            except Exception as e:
                                logger.info(f"    {idx}: [Error getting info] {str(e)}")

                        if step_data['input_value'] and str(step_data['input_value']).isdigit():
                            # 指定索引的情况
                            idx = int(step_data['input_value'])
                            if 0 <= idx < len(pages):
                                target_index = idx
                                should_switch = True
                        else:
                            # 自动模式：寻找一个不是当前页面的新页面
                            # 优先找列表末尾的（通常是新的）
                            candidates = [p for p in pages if p != current_page]
                            if candidates:
                                should_switch = True
                            elif len(pages) > 1:
                                # 如果有多个页面但都是 current_page (理论上不可能)，或者 current_page 不在 pages 里
                                # 只要页面数量增加，就应该切换
                                should_switch = True

                        if should_switch:
                            break

                        if time.time() - start_wait > timeout:
                            # 超时了
                            break

                        # 关键修改：使用 wait_for_timeout 代替 time.sleep
                        # time.sleep 会阻塞线程，导致 Playwright 无法接收新页面事件
                        self.current_page.wait_for_timeout(500)

                    # 获取目标页面
                    pages = self.current_page.context.pages
                    if target_index == -1:
                        # 自动模式
                        candidates = [p for p in pages if p != current_page]
                        if candidates:
                            # 切换到最新的一个非当前页面
                            target_page = candidates[-1]
                            final_target_index = pages.index(target_page)
                        else:
                            # 如果没有找到新页面
                            if len(pages) > 1:
                                # 备选：如果有多个页面，切换到最后一个
                                target_page = pages[-1]
                                final_target_index = len(pages) - 1
                            else:
                                raise Exception(
                                    f"切换标签页失败: 在 {timeout} 秒内未检测到新标签页打开 (当前页面数: {len(pages)})")
                    else:
                        target_page = pages[target_index]
                        final_target_index = target_index

                    # 将目标页面设为当前活动页面
                    target_page.bring_to_front()

                    # 等待页面稳定
                    # 新标签页可能需要时间加载和渲染
                    try:
                        # 等待网络空闲状态（页面加载完成）
                        target_page.wait_for_load_state('networkidle', timeout=10000)  # 增加到10秒
                        logger.info("  - 页面加载状态: networkidle")
                    except Exception as e:
                        # 如果networkidle超时，至少等待domcontentloaded
                        try:
                            target_page.wait_for_load_state('domcontentloaded', timeout=5000)  # 增加到5秒
                            logger.info("  - 页面加载状态: domcontentloaded")
                        except Exception as e2:
                            logger.info(f"  - 页面加载状态: 超时，继续执行 ({str(e2)[:50]})")

                    # 额外等待一小段时间，确保页面完全稳定
                    target_page.wait_for_timeout(1500)  # 使用 wait_for_timeout 代替 sleep

                    # 验证页面确实已切换
                    logger.info(f"  - 当前活动页面URL: {target_page.url}")
                    logger.info(f"  - 页面是否可见: {target_page.is_visible('body') if target_page else 'Unknown'}")

                    # 关键修复：直接更新实例变量！
                    self.current_page = target_page
                    step_result['switched_page'] = target_page
                    step_result['success'] = True

                    logger.info("✓ 切换标签页成功")
                    logger.info(f"  - 目标索引: {final_target_index}")
                    logger.info(f"  - 页面标题: {self.current_page.title()}")
                    logger.info("  - self.current_page已更新为新页面")

                else:
                    step_result['error'] = f'⚠ 未知的操作类型: {step_data["action_type"]}'

            else:
                # 没有元素的步骤（如等待、切换标签页、URL 断言）
                if step_data['action_type'] == 'wait':
                    self.current_page.wait_for_timeout(step_data['wait_time'])
                    step_result['success'] = True

                elif step_data['action_type'] == 'waitFor':
                    # 无元素的 waitFor（AI 生成的「等待页面加载完成」没有定位器）：
                    # 有元素分支里的 waitFor 实现覆盖不到这里，降级为有限休眠
                    self.current_page.wait_for_timeout(
                        min(max(step_data.get('wait_time') or 0, 3000), 15000))
                    step_result['success'] = True

                elif step_data['action_type'] == 'assert':
                    # URL 断言不需要元素
                    resolved_assert_value = resolve_variables(step_data['assert_value'])
                    if resolved_assert_value != step_data['assert_value']:
                        logger.info(f"  ✓ URL断言变量解析: {step_data['assert_value']} -> {resolved_assert_value}")

                    current_url = self.current_page.url
                    if step_data['assert_type'] == 'urlContains':
                        if resolved_assert_value in current_url:
                            step_result['success'] = True
                        else:
                            step_result['error'] = format_assert_failure(
                                'urlContains', resolved_assert_value, current_url,
                                original_value=step_data['assert_value'])
                    elif step_data['assert_type'] == 'urlEquals':
                        if current_url == resolved_assert_value:
                            step_result['success'] = True
                        else:
                            step_result['error'] = format_assert_failure(
                                'urlEquals', resolved_assert_value, current_url,
                                original_value=step_data['assert_value'])
                    elif step_data['assert_type'] == 'textContains':
                        # matcher 生成的断言步骤带元素时走别处；无元素的 textContains
                        # 按「页面文本包含」断言，期望值为 URL 片段时兜底比较当前 URL
                        body_text = ''
                        try:
                            body_text = self.current_page.inner_text('body') or ''
                        except Exception as body_err:
                            logger.info(f"  ⚠️ 读取页面文本失败: {str(body_err)[:80]}")
                        if resolved_assert_value in body_text:
                            step_result['success'] = True
                        elif resolved_assert_value in current_url:
                            logger.info("  ✓ 页面文本未命中，但当前 URL 包含期望值（跳转断言兜底）")
                            step_result['success'] = True
                        else:
                            step_result['error'] = format_assert_failure(
                                'textContains', resolved_assert_value,
                                body_text[:200] or '(页面文本为空)',
                                original_value=step_data['assert_value'])
                    else:
                        step_result['error'] = f"✗ 不支持的URL断言类型: {step_data['assert_type']}"

                elif step_data['action_type'] == 'switchTab':
                    # 切换标签页 - 同步版本（无需元素）

                    # 获取超时时间
                    # 强制使用至少5秒的超时时间，确保有足够时间等待新标签页打开
                    user_wait = step_data.get('wait_time', 0) or 0
                    if user_wait > 0:
                        timeout = max(user_wait / 1000, 5.0)
                    else:
                        timeout = 5.0

                    logger.info(f"🔄 开始执行切换标签页 (超时: {timeout}s)...")
                    start_wait = time.time()
                    current_page = self.current_page
                    target_index = -1

                    # 轮询等待新标签页
                    # 轮询等待新标签页
                    while True:
                        pages = self.current_page.context.pages
                        target_index = -1  # 默认切换到最新标签页
                        should_switch = False

                        # 调试日志：打印当前页面状态
                        logger.info(f"  [Debug] 当前页面列表 (数量: {len(pages)}):")
                        for idx, p in enumerate(pages):
                            is_current = " (Current)" if p == current_page else ""
                            try:
                                logger.info(f"    {idx}: {p.url} - {p.title()}{is_current}")
                            except Exception as e:
                                logger.info(f"    {idx}: [Error getting info] {str(e)}")

                        if step_data['input_value'] and str(step_data['input_value']).isdigit():
                            # 指定索引的情况
                            idx = int(step_data['input_value'])
                            if 0 <= idx < len(pages):
                                target_index = idx
                                should_switch = True
                        else:
                            # 自动模式：寻找一个不是当前页面的新页面
                            # 优先找列表末尾的（通常是新的）
                            candidates = [p for p in pages if p != current_page]
                            if candidates:
                                should_switch = True
                            elif len(pages) > 1:
                                # 如果有多个页面但都是 current_page (理论上不可能)，或者 current_page 不在 pages 里
                                # 只要页面数量增加，就应该切换
                                should_switch = True

                        if should_switch:
                            break

                        if time.time() - start_wait > timeout:
                            # 超时了
                            break

                        # 关键修改：使用 wait_for_timeout 代替 time.sleep
                        self.current_page.wait_for_timeout(500)

                    # 获取目标页面
                    pages = self.current_page.context.pages
                    if target_index == -1:
                        # 自动模式
                        candidates = [p for p in pages if p != current_page]
                        if candidates:
                            # 切换到最新的一个非当前页面
                            target_page = candidates[-1]
                            final_target_index = pages.index(target_page)
                        else:
                            # 如果没有找到新页面
                            if len(pages) > 1:
                                # 备选：如果有多个页面，切换到最后一个
                                target_page = pages[-1]
                                final_target_index = len(pages) - 1
                            else:
                                raise Exception(
                                    f"切换标签页失败: 在 {timeout} 秒内未检测到新标签页打开 (当前页面数: {len(pages)})")
                    else:
                        target_page = pages[target_index]
                        final_target_index = target_index

                    # 将目标页面设为当前活动页面
                    target_page.bring_to_front()

                    # 等待页面稳定
                    try:
                        # 等待网络空闲状态（页面加载完成）
                        target_page.wait_for_load_state('networkidle', timeout=10000)  # 增加到10秒
                        logger.info("  - 页面加载状态: networkidle")
                    except Exception as e:
                        # 如果networkidle超时，至少等待domcontentloaded
                        try:
                            target_page.wait_for_load_state('domcontentloaded', timeout=5000)  # 增加到5秒
                            logger.info("  - 页面加载状态: domcontentloaded")
                        except Exception as e2:
                            logger.info(f"  - 页面加载状态: 超时，继续执行 ({str(e2)[:50]})")

                    # 额外等待一小段时间，确保页面完全稳定
                    target_page.wait_for_timeout(1500)  # 使用 wait_for_timeout 代替 sleep

                    # 验证页面确实已切换
                    logger.info(f"  - 当前活动页面URL: {target_page.url}")
                    logger.info(f"  - 页面是否可见: {target_page.is_visible('body') if target_page else 'Unknown'}")

                    # 关键修复：直接更新实例变量！
                    self.current_page = target_page
                    step_result['switched_page'] = target_page
                    step_result['success'] = True

                    logger.info("✓ 切换标签页成功")
                    logger.info(f"  - 目标索引: {final_target_index}")
                    logger.info(f"  - 页面标题: {self.current_page.title()}")
                    logger.info("  - self.current_page已更新为新页面")

                elif step_data['action_type'] == 'openUrl':
                    # 地址栏导航类步骤（automation_flow 生成器标记）：直接 goto，
                    # 对象是浏览器地址栏而非页面元素，无需绑定
                    target = resolve_variables(step_data.get('input_value') or '')
                    if not target:
                        m = re.search(
                            r'(https?://[^\s，。；」"\'）)]+|/[A-Za-z0-9_\-/]+)',
                            step_data.get('description') or '')
                        target = m.group(1) if m else ''
                    if not target:
                        step_result['error'] = '✗ openUrl 缺少目标地址（input_value 与描述均未提供）'
                    else:
                        if not target.startswith('http'):
                            base = ''
                            try:
                                base = (self.test_suite.project.ui_base_url or '').rstrip('/')
                            except Exception:
                                pass
                            target = base + target if target.startswith('/') else f'{base}/{target}'
                        self.current_page.goto(target, wait_until='domcontentloaded', timeout=30000)
                        try:
                            self.current_page.wait_for_load_state('networkidle', timeout=10000)
                        except Exception:
                            pass
                        self.current_page.wait_for_timeout(800)
                        step_result['result'] = target
                        step_result['success'] = True
                        logger.info(f"✓ 地址栏导航成功: {target}")

                elif step_data['action_type'] in ('fill', 'click', 'getText', 'hover'):
                    # 未绑定元素步骤兜底（[需人工绑定]）：LLM 看页面现场按步骤描述定位，
                    # 成功则执行并在结果里携带定位信息，供编排侧自动登记元素并回填绑定
                    desc = re.sub(r'^\[需人工绑定\]\s*', '', step_data.get('description') or '').strip()
                    desc = desc or step_data['action_type']
                    healed = None
                    if self._can_self_heal():
                        healed = self._heal_via_llm(
                            self.current_page, desc, step_data['action_type'], '', '', [])
                    if healed:
                        strategy, value = healed
                        selector_h = self._pw_selector_for(strategy, value)
                        if step_data['action_type'] == 'fill':
                            resolved_value = resolve_variables(step_data.get('input_value') or '')
                            resolved_value = self._inject_login_value(resolved_value, step_data.get('description'))
                            self.current_page.fill(selector_h, resolved_value, timeout=15000)
                        elif step_data['action_type'] == 'click':
                            self.current_page.click(selector_h, timeout=15000)
                        elif step_data['action_type'] == 'getText':
                            step_result['result'] = self.current_page.text_content(selector_h, timeout=15000)
                        else:
                            self.current_page.hover(selector_h, timeout=15000)
                        step_result['success'] = True
                        step_result['healed'] = True
                        step_result['healed_locator'] = {'strategy': strategy, 'value': value}
                        step_result['step_id'] = step_data.get('id')
                        try:
                            step_result['page_url'] = self.current_page.url
                        except Exception:
                            pass
                        logger.info(f"✓ 未绑定步骤自愈执行成功: {desc} → {strategy}={value}")
                    else:
                        step_result['error'] = (
                            f"✗ 步骤未绑定元素且自愈定位失败（LLM 未配置或定位不到），"
                            f"请在编排详情人工绑定后重跑: {desc}")

        except Exception as e:
            # 格式化为详细的错误信息，与playwright_engine.py保持一致
            execution_time = round(time.time() - start_time, 2)

            # 提取详细的错误信息（改进版）
            error_str = str(e)
            error_type = type(e).__name__

            # 尝试提取更详细的 Playwright 异常信息
            try:
                # Playwright 异常可能包含更详细的信息
                if hasattr(e, 'message') and e.message:
                    error_str = e.message
                # TimeoutError 通常有更详细的描述
                elif hasattr(e, 'args') and e.args:
                    error_str = str(e.args[0]) if len(e.args) > 0 else error_str
            except Exception as e:
                logger.debug("提取异常详情失败: %s", e)  # 如果提取失败，使用原始 error_str

            # 添加异常类型信息（如果还没有）
            if error_type not in error_str and error_type != 'Exception':
                error_str = f"{error_type}: {error_str}"

            # 判断是否是超时错误
            is_timeout = 'Timeout' in error_str or 'timeout' in error_str
            element_name_err = step_data['element'].get('name', '未知元素') if step_data.get('element') else '页面'
            locator_info_err = f"{step_data['element']['locator_strategy']}={step_data['element']['locator_value']}" if step_data.get('element') else '无'

            if is_timeout:
                step_result['error'] = format_timeout_error(
                    element_name_err, locator_info_err.split('=')[0] if '=' in locator_info_err else 'css',
                    locator_info_err.split('=')[1] if '=' in locator_info_err else locator_info_err,
                    0, execution_time, error_str)
            else:
                step_result['error'] = format_execution_error(
                    element_name_err,
                    locator_info_err.split('=')[0] if '=' in locator_info_err else 'css',
                    locator_info_err.split('=')[1] if '=' in locator_info_err else locator_info_err,
                    execution_time, error_str)

            # 追加候选定位诊断（展示每个候选的实时匹配数，便于定位回放失败原因）
            try:
                step_result['error'] = (step_result['error'] or '') + self._candidate_diagnosis(
                    step_data.get('element'), locator_strategy, locator_value)
            except Exception:
                pass

            # 打印详细日志便于调试
            logger.info("❌ Playwright 步骤执行失败:")
            logger.info(f"   异常类型: {error_type}")
            logger.info(f"   错误信息: {error_str[:500]}")  # 限制长度避免刷屏

        return step_result

    def _write_allure_case_result(self, allure_generator, case_result):
        """将单个用例执行结果写入 Allure result JSON"""
        try:
            case_status = case_result.get("status", "skipped")
            case_name = case_result.get("test_case_name", "未知用例")
            steps = case_result.get("steps", [])

            # 将执行步骤转换为 Allure 步骤
            allure_steps = []
            for step in steps:
                allure_step = {
                    "name": step.get("description", step.get("action_type", "步骤")),
                    "status": "passed" if bool(step.get("success", step.get("status") == "passed")) else "failed",
                    "start": 0,
                    "stop": 0,
                }
                allure_steps.append(allure_step)

            # 构建截图附件
            attachments = []
            screenshots = case_result.get("screenshots", [])
            for screenshot in screenshots:
                if isinstance(screenshot, str):
                    # 复制截图到 results_dir
                    dest_name = allure_generator.copy_attachment(screenshot)
                    if dest_name:
                        attachments.append(
                            allure_generator.build_attachment_entry(dest_name, "截图")
                        )

            allure_generator.write_case_result(
                case_name=case_name,
                status=case_status,
                description=(case_result.get('error') or '')[:300],
                steps=allure_steps,
                attachments=attachments,
            )
        except Exception as e:
            logger.info(f"[Allure] 写入用例结果异常: {e}")

    def _generate_allure_report(self, allure_generator):
        """生成 Allure HTML 报告并保存到执行记录"""
        try:
            html_path = allure_generator.generate_html()
            report_url = allure_generator.get_report_url()
            if report_url:
                self.execution.report_url = report_url
                self.execution.save(update_fields=["report_url"])
                logger.info(f"[Allure] 报告已生成: {report_url}")
            else:
                logger.info("[Allure] 报告生成失败，report_url 为空")
        except Exception as e:
            logger.info(f"[Allure] 报告生成异常: {e}")

    def run_with_selenium(self):
        """使用 Selenium 执行测试"""
        start_time = time.time()
        passed = 0
        failed = 0
        skipped = 0

        # 预先获取所有测试用例的步骤数据，避免在Selenium上下文中访问ORM
        test_cases_data = []
        for test_case in self.test_cases:
            case_data = {
                'id': test_case.id,
                'name': test_case.name,
                'project_id': self.test_suite.project.id,
                'steps': []
            }

            # 获取步骤并预先加载所有相关数据
            steps = test_case.steps.select_related('element', 'element__locator_strategy').order_by('step_number')
            for step in steps:
                step_data = {
                    'id': step.id,
                    'step_number': step.step_number,
                    'action_type': step.action_type,
                    'description': step.description,
                    'input_value': step.input_value,
                    'key_value': getattr(step, 'key_value', '') or '',
                    'wait_time': step.wait_time,
                    'assert_type': step.assert_type,
                    'assert_value': step.assert_value,
                    'element': None
                }

                # 如果有元素，预先获取元素数据
                if step.element:
                    step_data['element'] = {
                        'id': step.element.id,
                        'name': step.element.name,
                        'locator_value': step.element.locator_value,
                        'locator_strategy': step.element.locator_strategy.name if step.element.locator_strategy else 'css',
                        'backup_locators': step.element.backup_locators or []
                    }

                case_data['steps'].append(step_data)

            test_cases_data.append(case_data)

        # 预先创建所有测试用例执行记录（不设置 started_at，等实际执行时再设置）
        case_executions = {}
        for case_data in test_cases_data:
            case_execution = TestCaseExecution.objects.create(
                test_case_id=case_data['id'],
                project_id=case_data['project_id'],
                test_suite=self.test_suite,
                execution_source='suite',
                status='pending',  # 初始状态为 pending
                engine=self.engine,
                browser=self.browser,
                headless=self.headless,
                created_by=self.executed_by
                # 注意：不设置 started_at，等用例实际开始执行时再设置
            )
            case_executions[case_data['id']] = case_execution

        # 初始化 Allure 报告生成器（Selenium）
        allure_generator = UIAllureReportGenerator(execution_id=self.execution.id)

        # 优化：整个测试套件共用一个浏览器实例，避免频繁启动/关闭
        # 注意：Safari 不支持浏览器复用（会话管理问题），需要每个用例独立启动
        logger.info(f"准备执行 {len(test_cases_data)} 个测试用例")

        # Safari 需要独立浏览器实例，其他浏览器可以复用
        use_browser_reuse = self.browser != 'safari'

        if use_browser_reuse:
            # 在套件开始时启动一次浏览器（Chrome/Firefox/Edge）
            driver = None
            try:
                driver = self.create_selenium_driver()
                logger.info("✓ 浏览器已启动（将复用于所有用例）\n")
            except Exception as e:
                logger.info(f"✗ 浏览器启动失败: {str(e)}")
                # 标记所有用例为失败
                for case_data in test_cases_data:
                    self.results.append({
                        'test_case_id': case_data['id'],
                        'test_case_name': case_data['name'],
                        'status': 'failed',
                        'steps': [],
                        'error': f"浏览器启动失败: {str(e)}",
                        'start_time': datetime.now().isoformat(),
                        'end_time': datetime.now().isoformat(),
                        'screenshots': []
                    })
                    failed += 1
                # 更新执行记录并返回
                for case_result in self.results:
                    case_execution = case_executions[case_result['test_case_id']]
                    case_execution.status = 'failed'
                    case_execution.finished_at = timezone.now()
                    case_execution.execution_time = 0
                    case_execution.error_message = case_result['error']
                    case_execution.save()
                duration = time.time() - start_time
                self.update_execution_result('FAILED', 0, len(test_cases_data), 0, duration)
                return
        else:
            # Safari：不预先启动浏览器，每个用例独立启动
            driver = None
            logger.info("ℹ️  Safari 浏览器将为每个用例独立启动（Safari 不支持浏览器复用）\n")

        # 执行所有测试用例
        for i, case_data in enumerate(test_cases_data, 1):
            logger.info(f"\n{'=' * 60}")
            logger.info(f"正在执行第 {i}/{len(test_cases_data)} 个用例: {case_data['name']}")
            logger.info(f"{'=' * 60}")

            # 记录用例实际开始执行时间
            case_execution = case_executions[case_data['id']]
            case_execution.started_at = timezone.now()
            case_execution.status = 'running'
            case_execution.save()

            # Safari：为每个用例启动新的浏览器
            if not use_browser_reuse:
                try:
                    driver = self.create_selenium_driver()
                    logger.info("✓ Safari 浏览器已启动")
                except Exception as e:
                    logger.info(f"✗ Safari 浏览器启动失败: {str(e)}")
                    self.results.append({
                        'test_case_id': case_data['id'],
                        'test_case_name': case_data['name'],
                        'status': 'failed',
                        'steps': [],
                        'error': f"浏览器启动失败: {str(e)}",
                        'start_time': datetime.now().isoformat(),
                        'end_time': datetime.now().isoformat(),
                        'screenshots': []
                    })
                    failed += 1
                    # 更新执行记录
                    case_execution.status = 'failed'
                    case_execution.finished_at = timezone.now()
                    case_execution.execution_time = (
                                case_execution.finished_at - case_execution.started_at).total_seconds()
                    case_execution.error_message = f"浏览器启动失败: {str(e)}"
                    case_execution.save()
                    continue

            try:
                # 在每个用例开始前清理浏览器状态（仅对复用浏览器的情况，且跳过第1个用例）
                # 第1个用例浏览器刚启动，无需清理；从第2个用例开始才需要清理
                if use_browser_reuse and i > 1:
                    try:
                        logger.info("🧹 清理浏览器状态...")
                        # 清除所有 Cookie
                        driver.delete_all_cookies()
                        # 清除 localStorage 和 sessionStorage
                        driver.execute_script("window.localStorage.clear();")
                        driver.execute_script("window.sessionStorage.clear();")
                        logger.info("✓ 浏览器状态已清理")
                    except Exception as clean_error:
                        logger.info(f"⚠️  清理浏览器状态失败: {str(clean_error)}，继续执行...")
                        pass  # 如果清理失败，继续执行

                # 导航到项目UI基础URL
                # FIX-1: Project 统一后无 base_url 字段（方案B），改读 ui_base_url
                if self.test_suite.project.ui_base_url:
                    try:
                        logger.info(f"正在导航到: {self.test_suite.project.ui_base_url}")

                        # 检测是否在Linux服务器环境
                        is_linux = platform.system() == 'Linux'

                        # 导航到URL
                        driver.get(self.test_suite.project.ui_base_url)

                        # 等待页面基本加载完成
                        # 在服务器环境（特别是无头模式）需要更长的等待时间
                        try:
                            WebDriverWait(driver, 15 if is_linux else 10).until(
                                lambda d: d.execute_script("return document.readyState") == "complete"
                            )
                        except Exception as e:
                            logger.debug("等待页面 readyState 超时: %s", e)  # 即使超时也继续执行

                        # 额外等待，确保动态内容加载（Vue/React等SPA应用）
                        extra_wait = 3 if is_linux else 2
                        time.sleep(extra_wait)

                        logger.info(
                            f"✓ 成功导航到: {self.test_suite.project.ui_base_url} (已等待页面加载完成，额外{extra_wait}秒)")
                    except Exception as e:
                        logger.info(f"✗ 导航失败: {str(e)}")
                        # 导航失败，记录错误并继续下一个用例
                        self.results.append({
                            'test_case_id': case_data['id'],
                            'test_case_name': case_data['name'],
                            'status': 'failed',
                            'steps': [],
                            'error': f"导航到基础URL失败: {str(e)}",
                            'start_time': datetime.now().isoformat(),
                            'end_time': datetime.now().isoformat(),
                            'screenshots': []
                        })
                        failed += 1
                        continue

                # 执行测试用例
                case_result = self.execute_test_case_selenium_no_db(driver, case_data)
                self.results.append(case_result)
                logger.info(f"✓ 用例执行完成，状态: {case_result['status']}")

                # 写入 Allure 结果
                self._write_allure_case_result(allure_generator, case_result)

                # 立即更新该用例的执行记录（包含准确的执行时间）
                case_execution = case_executions[case_data['id']]
                case_execution.status = case_result['status']
                case_execution.finished_at = timezone.now()
                case_execution.execution_time = (case_execution.finished_at - case_execution.started_at).total_seconds()
                case_execution.execution_logs = json.dumps(case_result['steps'], ensure_ascii=False)
                if case_result['error']:
                    case_execution.error_message = case_result['error']
                if case_result.get('screenshots'):
                    case_execution.screenshots = case_result['screenshots']
                case_execution.save()

                logger.info(f"⏱️  执行时长: {case_execution.execution_time:.2f}秒")

                if case_result['status'] == 'passed':
                    passed += 1
                elif case_result['status'] == 'failed':
                    failed += 1
                else:
                    skipped += 1

            except Exception as e:
                logger.info(f"✗ 用例执行出现异常: {str(e)}")
                # 记录异常
                self.results.append({
                    'test_case_id': case_data['id'],
                    'test_case_name': case_data['name'],
                    'status': 'failed',
                    'steps': [],
                    'error': f"用例执行异常: {str(e)}",
                    'start_time': datetime.now().isoformat(),
                    'end_time': datetime.now().isoformat(),
                    'screenshots': []
                })
                failed += 1

                # 更新执行记录
                case_execution = case_executions[case_data['id']]
                case_execution.status = 'failed'
                case_execution.finished_at = timezone.now()
                case_execution.execution_time = (case_execution.finished_at - case_execution.started_at).total_seconds()
                case_execution.error_message = f"用例执行异常: {str(e)}"
                case_execution.save()

            finally:
                # Safari：每个用例执行完都关闭浏览器
                if not use_browser_reuse and driver:
                    try:
                        driver.quit()
                        logger.info("✓ Safari 浏览器已关闭\n")
                    except Exception as e:
                        logger.info(f"✗ 关闭 Safari 浏览器时出错: {str(e)}\n")
                    driver = None

        # 所有用例执行完毕后，关闭浏览器（仅对复用浏览器的情况）
        if use_browser_reuse and driver:
            try:
                logger.info(f"\n{'=' * 60}")
                logger.info("正在关闭浏览器...")
                driver.quit()
                logger.info("✓ 浏览器已关闭")
                logger.info(f"{'=' * 60}\n")
            except Exception as e:
                logger.info(f"✗ 关闭浏览器时出错: {str(e)}")

        # 注意：每个用例的执行记录已在执行过程中实时更新，不需要在这里统一更新

        # 生成 Allure HTML 报告
        self._generate_allure_report(allure_generator)

        duration = time.time() - start_time
        status = 'SUCCESS' if failed == 0 else 'FAILED'
        self.update_execution_result(status, passed, failed, skipped, duration)

    def create_selenium_driver(self):
        """创建 Selenium WebDriver"""
        os.environ['WDM_LOG_LEVEL'] = '0'
        os.environ['WDM_PRINT_FIRST_LINE'] = 'False'

        from apps.ui_automation.selenium_engine import SeleniumTestEngine

        is_available, error_msg = SeleniumTestEngine.check_browser_available(self.browser)
        if not is_available:
            install_tips = {
                'chrome': 'brew install --cask google-chrome',
                'firefox': 'brew install --cask firefox',
                'edge': 'brew install --cask microsoft-edge',
            }
            tip = install_tips.get(self.browser, '')
            full_error = f"{error_msg}\n\n💡 安装命令（macOS）：{tip}" if tip else error_msg
            raise Exception(full_error)

        if self.browser == 'firefox':
            return self._create_firefox_driver()
        elif self.browser == 'safari':
            return self._create_safari_driver()
        elif self.browser == 'edge':
            return self._create_edge_driver()
        else:
            # chrome 和其他未知浏览器默认使用 Chrome 配置
            return self._create_chrome_driver()

    def _create_chrome_driver(self):
        """创建 Chrome WebDriver"""
        from selenium.webdriver.chrome.service import Service as ChromeService
        from webdriver_manager.chrome import ChromeDriverManager

        options = ChromeOptions()
        if self.headless:
            options.add_argument('--headless')
        options.add_argument('--disable-blink-features=AutomationControlled')
        options.add_argument('--disable-gpu')
        options.add_argument('--no-sandbox')
        options.add_argument('--disable-dev-shm-usage')
        options.add_argument('--window-size=1920,1080')

        options.add_experimental_option('excludeSwitches', ['enable-automation', 'enable-logging'])
        options.add_experimental_option('useAutomationExtension', False)

        prefs = {
            'credentials_enable_service': False,
            'profile.password_manager_enabled': False,
            'profile.default_content_setting_values.notifications': 2,
            'autofill.profile_enabled': False,
            'profile.default_content_setting_values.automatic_downloads': 1,
            'password_manager_leak_detection': False,
            'safebrowsing.enabled': False,
            'safebrowsing.disable_download_protection': True,
            'intl.accept_languages': 'zh-CN,zh,en-US,en',
            'profile.exit_type': 'Normal',
        }
        options.add_experimental_option('prefs', prefs)

        disabled_features = [
            'PasswordLeakDetection', 'PrivacySandboxSettings4', 'TranslateUI',
            'SavePasswordBubble', 'AutofillServerCommunication', 'CreditCardSave',
            'HeaderUI', 'AccountConsistency',
        ]
        options.add_argument(f'--disable-features={",".join(disabled_features)}')
        options.add_argument('--disable-infobars')
        options.add_argument('--disable-save-password-bubble')
        options.add_argument('--disable-password-generation')
        options.add_argument('--disable-password-manager-reauthentication')
        options.add_argument('--disable-popup-blocking')
        options.add_argument('--disable-notifications')
        options.add_argument('--no-default-browser-check')
        options.add_argument('--no-first-run')
        options.add_argument('--ignore-certificate-errors')
        options.add_argument('--ignore-ssl-errors')
        options.add_argument('--password-store=basic')
        options.add_argument('--use-mock-keychain')
        options.add_argument('--disable-background-timer-throttling')
        options.add_argument('--disable-renderer-backgrounding')
        options.add_argument('--disable-device-discovery-notifications')

        service = ChromeService(ChromeDriverManager().install())
        return webdriver.Chrome(service=service, options=options)

    def _create_firefox_driver(self):
        """创建 Firefox WebDriver"""
        from selenium.webdriver.firefox.service import Service as FirefoxService
        from webdriver_manager.firefox import GeckoDriverManager

        options = FirefoxOptions()
        if self.headless:
            options.add_argument('--headless')
        options.add_argument('--width=1920')
        options.add_argument('--height=1080')

        options.set_preference('browser.cache.disk.enable', False)
        options.set_preference('browser.cache.memory.enable', True)
        options.set_preference('browser.cache.offline.enable', False)
        options.set_preference('network.http.use-cache', False)
        options.set_preference('browser.startup.homepage', 'about:blank')
        options.set_preference('startup.homepage_welcome_url', 'about:blank')
        options.set_preference('startup.homepage_welcome_url.additional', 'about:blank')
        options.set_preference('app.update.auto', False)
        options.set_preference('app.update.enabled', False)
        options.set_preference('extensions.update.enabled', False)
        options.set_preference('extensions.update.autoUpdateDefault', False)
        options.set_preference('network.http.accept_unknown_certificate_issuer', True)
        options.set_preference('network.stricttransportsecurity.preloadlist', False)
        options.set_preference('browser.ssl_override_behavior', 2)

        service = FirefoxService(GeckoDriverManager().install())
        return webdriver.Firefox(service=service, options=options)

    def _create_safari_driver(self):
        """创建 Safari WebDriver"""
        try:
            driver = webdriver.Safari()
            driver.set_window_size(1920, 1080)
            return driver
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

    def _create_edge_driver(self):
        """创建 Edge WebDriver"""
        from selenium.webdriver.edge.service import Service as EdgeService
        from webdriver_manager.microsoft import EdgeChromiumDriverManager

        options = EdgeOptions()
        if self.headless:
            options.add_argument('--headless')
        options.add_argument('--disable-gpu')
        options.add_argument('--no-sandbox')
        options.add_argument('--disable-dev-shm-usage')
        options.add_argument('--window-size=1920,1080')
        options.add_argument('--ignore-certificate-errors')
        options.add_argument('--ignore-ssl-errors')

        service = EdgeService(EdgeChromiumDriverManager().install())
        return webdriver.Edge(service=service, options=options)

    def execute_test_case_selenium_no_db(self, driver, case_data):
        """使用 Selenium 执行单个测试用例（不访问数据库）

        Args:
            driver: Selenium WebDriver对象
            case_data: 预先准备的用例数据字典，包含id, name, project_id, steps等
        """
        # 自愈节流按「每用例」复位（与设计文档一致：每用例自愈次数上限 max_self_heal）
        self._self_heal_count = 0
        result = {
            'test_case_id': case_data['id'],
            'test_case_name': case_data['name'],
            'status': 'passed',
            'steps': [],
            'error': None,
            'start_time': datetime.now().isoformat(),
            'screenshots': []
        }

        try:
            # 遍历预先准备好的步骤数据
            for step_data in case_data['steps']:
                step_result = self.execute_step_selenium(driver, step_data)
                result['steps'].append(step_result)

                # 步骤执行完后添加短暂延迟，确保页面状态稳定
                # 特别是点击操作后，可能触发动画、下拉框展开等
                if step_result['success'] and step_data['action_type'] in ['click', 'fill', 'hover']:
                    # 点击操作后等待更长时间（下拉框展开动画）
                    if step_data['action_type'] == 'click':
                        time.sleep(0.8)  # 等待800ms，确保下拉框完全展开
                    else:
                        time.sleep(0.3)  # 其他操作等待300ms

                # 如果步骤失败,捕获失败截图
                if not step_result['success']:
                    result['status'] = 'failed'
                    # 使用step的error信息作为case的error
                    result['error'] = step_result.get('error', f"步骤 {step_data['step_number']} 执行失败")

                    # 捕获失败截图
                    try:
                        screenshot_bytes = driver.get_screenshot_as_png()
                        screenshot_base64 = base64.b64encode(screenshot_bytes).decode()
                        result['screenshots'].append({
                            'url': f'data:image/png;base64,{screenshot_base64}',
                            'description': f'步骤 {step_data["step_number"]} 失败截图: {step_data.get("description", "")}',
                            'step_number': step_data['step_number'],
                            'timestamp': datetime.now().isoformat()
                        })
                    except Exception as screenshot_error:
                        logger.info(f"捕获失败截图失败: {str(screenshot_error)}")

                    break

        except Exception as e:
            result['status'] = 'failed'
            result['error'] = str(e)

            # 捕获异常截图
            try:
                screenshot_bytes = driver.get_screenshot_as_png()
                screenshot_base64 = base64.b64encode(screenshot_bytes).decode()
                result['screenshots'].append({
                    'url': f'data:image/png;base64,{screenshot_base64}',
                    'description': f'异常截图: {str(e)}',
                    'step_number': None,
                    'timestamp': datetime.now().isoformat()
                })
            except Exception as screenshot_error:
                logger.info(f"捕获异常截图失败: {str(screenshot_error)}")

        result['end_time'] = datetime.now().isoformat()
        return result

    def execute_test_case_selenium(self, driver, case_data):
        """使用 Selenium 执行单个测试用例 - 已弃用，保留用于���后兼容

        Args:
            driver: Selenium WebDriver对象
            case_data: 预先准备的用例数据字典，包含id, name, project_id, steps等
        """
        result = {
            'test_case_id': case_data['id'],
            'test_case_name': case_data['name'],
            'status': 'passed',
            'steps': [],
            'error': None,
            'start_time': datetime.now().isoformat()
        }

        case_execution = TestCaseExecution.objects.create(
            test_case_id=case_data['id'],
            project_id=case_data['project_id'],
            status='running',
            browser=self.browser,
            created_by=self.executed_by,
            started_at=timezone.now()
        )

        try:
            # 遍历预先准备好的步骤数据
            for step_data in case_data['steps']:
                step_result = self.execute_step_selenium(driver, step_data)
                result['steps'].append(step_result)

                if not step_result['success']:
                    result['status'] = 'failed'
                    # 使用step的error信息作为case的error
                    result['error'] = step_result.get('error', f"步骤 {step_data['step_number']} 执行失败")
                    break

            # 更新用例执行记录
            case_execution.status = result['status']
            case_execution.finished_at = timezone.now()
            case_execution.execution_time = (case_execution.finished_at - case_execution.started_at).total_seconds()
            case_execution.execution_logs = json.dumps(result['steps'], ensure_ascii=False)
            if result['error']:
                case_execution.error_message = result['error']
            case_execution.save()

        except Exception as e:
            result['status'] = 'failed'
            result['error'] = str(e)

            case_execution.status = 'error'
            case_execution.error_message = str(e)
            case_execution.finished_at = timezone.now()
            case_execution.save()

        result['end_time'] = datetime.now().isoformat()
        return result

    def execute_step_selenium(self, driver, step_data):
        """使用 Selenium 执行单个步骤

        Args:
            driver: Selenium WebDriver对象
            step_data: 预先准备的步骤数据字典
        """
        from selenium.common.exceptions import (TimeoutException, StaleElementReferenceException,
                                                ElementNotInteractableException)
        start_time = time.time()

        step_result = {
            'step_number': step_data['step_number'],
            'action_type': step_data['action_type'],
            'description': step_data['description'],
            'success': False,
            'error': None
        }

        try:
            if step_data['element']:
                element = step_data['element']
                locator_value = element['locator_value']
                locator_strategy = element['locator_strategy'].lower()
                element_name = element.get('name', '未知元素')

                # 候选定位链回退：主定位器未精确命中时，依次尝试 backup_locators
                backups = element.get('backup_locators') or []
                if backups:
                    try:
                        locator_strategy, locator_value = self._resolve_candidate_selenium(
                            driver, locator_strategy, locator_value, backups)
                    except Exception:
                        pass

                # 根据定位策略获取元素
                wait = WebDriverWait(driver, step_data['wait_time'] / 1000)

                # 自动修正定位策略：如果值以 // 开头，强制使用 XPath
                if locator_value.startswith('//') or locator_value.startswith('xpath='):
                    locator_strategy = 'xpath'
                    if locator_value.startswith('xpath='):
                        locator_value = locator_value[6:]

                # 根据定位策略构造 Playwright 选择器
                if locator_strategy in ['css', 'css selector']:
                    by = By.CSS_SELECTOR
                elif locator_strategy == 'xpath':
                    by = By.XPATH
                elif locator_strategy == 'id':
                    by = By.ID
                elif locator_strategy == 'name':
                    by = By.NAME
                elif locator_strategy in ['class', 'class name']:
                    by = By.CLASS_NAME
                elif locator_strategy in ['tag', 'tag name']:
                    by = By.TAG_NAME
                elif locator_strategy == 'link text':
                    by = By.LINK_TEXT
                elif locator_strategy == 'partial link text':
                    by = By.PARTIAL_LINK_TEXT
                else:
                    by = By.CSS_SELECTOR

                # 定义重试次数（用于所有操作类型）
                max_retries = 3

                # 根据操作类型选择合适的等待条件
                if step_data['action_type'] == 'click':
                    # 检测是否是原生HTML select的option元素（优先检测）
                    is_native_select_option = (
                            (
                                        'option[' in locator_value or ' > option' in locator_value or '//option' in locator_value) or
                            ('select' in locator_value.lower() and 'option' in locator_value.lower())
                    )

                    # 对于原生HTML select的option，使用Selenium的select类
                    if is_native_select_option:
                        from selenium.webdriver.support.ui import Select
                        logger.info("[Selenium-调试] 检测到原生HTML select元素，使用Select类...")

                        # 提取option的value值
                        option_value_match = re.search(r'option\[value=["\']([^"\']+)["\']\]', locator_value)
                        option_value_xpath_match = re.search(r'option\[@value=["\']([^"\']+)["\']\]', locator_value)

                        option_value = None
                        if option_value_match:
                            option_value = option_value_match.group(1)
                        elif option_value_xpath_match:
                            option_value = option_value_xpath_match.group(1)
                        else:
                            option_value = '1'  # 默认值

                        # 构造select元素的定位器（去掉option部分）
                        select_locator_value = re.sub(r'\s*>\s*option\[.*?\]', '', locator_value)
                        select_locator_value = re.sub(r'\s+option\[.*?\]', '', select_locator_value)
                        select_locator_value = re.sub(r'//option\[.*?\]', '', select_locator_value)

                        logger.info(f"[Selenium-调试] Select定位器: {select_locator_value}, Option值: {option_value}")

                        try:
                            # 查找select元素
                            select_element = wait.until(EC.presence_of_element_located((by, select_locator_value)))

                            # 使用Select类选择选项
                            select_obj = Select(select_element)
                            select_obj.select_by_value(option_value)

                            step_result['success'] = True
                            logger.info("✓ 选择下拉框选项成功 (Select.select_by_value)")
                            # 成功处理select，跳过后续逻辑
                            native_select_handled = True
                        except Exception as e:
                            logger.info(f"✗ Select类失败: {e}")
                            # 如果失败，继续尝试普通点击
                            native_select_handled = False
                    else:
                        native_select_handled = False

                    # 只有当原生select处理失败或不是原生select时，才继续后续逻辑
                    if not native_select_handled:
                        # 点击操作：等待元素可点击（解决 stale element 问题）
                        # 通过定位器特征自动识别下拉框选项
                        is_dropdown_option = (
                                'dropdown' in locator_value.lower() or
                                'el-select' in locator_value.lower() or
                                'role="option"' in element_name.lower() or
                                '下拉' in element_name or
                                '选项' in element_name or
                                'el-select-dropdown__item' in locator_value.lower() or
                                ('//li' in locator_value and 'span=' in locator_value)  # XPath 下拉框模式
                        )

                        if is_dropdown_option:
                            # 下拉框选项：特殊处理，遍历所有匹配元素找到可见的那个
                            logger.info("  检测到下拉框选项（定位器匹配），尝试查找可见元素...")

                            # 自定义等待逻辑：轮询查找可见元素
                            end_time = time.time() + (step_data['wait_time'] / 1000)
                            found_visible = False

                            while time.time() < end_time:
                                try:
                                    # 查找所有匹配元素
                                    elements = driver.find_elements(by, locator_value)
                                    for el in elements:
                                        if el.is_displayed():
                                            element_obj = el
                                            found_visible = True
                                            logger.info("  ✓ 找到可见的下拉框选项")
                                            break

                                    if found_visible:
                                        break

                                    time.sleep(0.5)
                                except Exception:
                                    logger.debug("Retry after dropdown wait exception", exc_info=True)
                                    time.sleep(0.5)

                            if not found_visible:
                                # 如果没找到可见元素，回退到默认行为（可能会抛出超时）
                                logger.info("  ⚠️ 未找到可见的下拉框选项，尝试默认等待...")
                                element_obj = wait.until(EC.visibility_of_element_located((by, locator_value)))
                        else:
                            element_obj = wait.until(EC.element_to_be_clickable((by, locator_value)))
                        # 动态自愈定位（P0）：点击定位失败则交由 LLM 兜底重定位一次（只改定位，不动断言）
                        try:
                            if is_dropdown_option and not found_visible:
                                element_obj = wait.until(EC.visibility_of_element_located((by, locator_value)))
                            elif not is_dropdown_option:
                                element_obj = wait.until(EC.element_to_be_clickable((by, locator_value)))
                        except (TimeoutException, ElementNotInteractableException):
                            if self._can_self_heal():
                                healed = self._heal_via_llm(
                                    driver, element_name, 'click', locator_strategy, locator_value, backups,
                                    element_ref=(step_data.get('element') or {}).get('id'))
                                if healed:
                                    locator_strategy, locator_value = healed
                                    by = self._by_for_strategy(locator_strategy)
                                    if is_dropdown_option and not found_visible:
                                        element_obj = wait.until(EC.visibility_of_element_located((by, locator_value)))
                                    else:
                                        element_obj = wait.until(EC.element_to_be_clickable((by, locator_value)))
                                else:
                                    raise
                            else:
                                raise
                    else:
                        # 其他操作：等待元素出现
                        try:
                            element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))
                        except TimeoutException:
                            if self._can_self_heal():
                                healed = self._heal_via_llm(
                                    driver, element_name, 'input', locator_strategy, locator_value, backups,
                                    element_ref=(step_data.get('element') or {}).get('id'))
                                if healed:
                                    locator_strategy, locator_value = healed
                                    by = self._by_for_strategy(locator_strategy)
                                    element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))
                                else:
                                    raise
                            else:
                                raise

                    # click操作的实际执行逻辑（使用 stale element 重试机制）
                    for attempt in range(max_retries):
                        try:
                            # 每次重试都重新查找元素（解决stale element问题）
                            if attempt > 0:
                                logger.info(f"⚠️  重新查找元素（Stale Element 重试）... (尝试 {attempt + 1}/{max_retries})")
                                # 增加等待时间，让页面 DOM 稳定（对于 Vue/React 应用很重要）
                                wait_time = 1.0 if attempt == 1 else 1.5  # 第一次重试等1秒，第二次重试等1.5秒
                                logger.info(f"等待 {wait_time}秒 让页面稳定...")
                                time.sleep(wait_time)
                                # 重新定位元素
                                if is_dropdown_option:
                                    element_obj = wait.until(EC.visibility_of_element_located((by, locator_value)))
                                else:
                                    element_obj = wait.until(EC.element_to_be_clickable((by, locator_value)))
                                # 等待元素状态稳定
                                time.sleep(0.3)
                                logger.info("✓ 元素重新定位成功")

                            # 对于下拉框选项，先滚动到可视区域
                            if 'dropdown' in locator_value.lower() or 'el-select' in locator_value.lower() or '下拉' in element_name or '选项' in element_name:
                                try:
                                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});",
                                                          element_obj)
                                    time.sleep(0.3)  # 等待滚动完成
                                except Exception as e:
                                    logger.debug("元素滚动失败: %s", e)

                            # 如果是 el-select 容器，尝试点击内部的可点击区域
                            if 'el-select' in locator_value.lower() and 'ancestor::' in locator_value.lower():
                                # 这是点击 el-select 容器，需要找到真正的触发器
                                try:
                                    # 尝试找到并点击内部的 input 或 wrapper
                                    clickable = element_obj.find_element(By.CSS_SELECTOR, '.el-select__wrapper, input')
                                    clickable.click()
                                except Exception:
                                    # 如果找不到，直接点击容器
                                    logger.debug("Inner element not found, falling back to container click", exc_info=True)
                                    element_obj.click()
                            else:
                                element_obj.click()

                            step_result['success'] = True
                            break
                        except StaleElementReferenceException:
                            if attempt < max_retries - 1:
                                logger.info(f"⚠️  元素过期，正在重试... ({attempt + 1}/{max_retries})")
                                # 继续下一次循环，会重新查找元素
                                continue
                            else:
                                raise
                        except Exception as click_error:
                            # 如果是下拉框选项且点击失败，尝试使用 JavaScript 点击
                            if attempt < max_retries - 1 and (
                                    'not visible' in str(click_error).lower() or 'not interactable' in str(
                                    click_error).lower()):
                                logger.info(f"⚠️  元素不可交互，尝试使用 JavaScript 点击... ({attempt + 1}/{max_retries})")
                                try:
                                    driver.execute_script("arguments[0].click();", element_obj)
                                    step_result['success'] = True
                                    break
                                except Exception:
                                    if attempt < max_retries - 1:
                                        logger.debug(f"Click retry attempt {attempt + 1}/{max_retries}", exc_info=True)
                                        time.sleep(0.5)
                                        # 重新定位
                                        if 'dropdown' in locator_value.lower() or 'el-select' in locator_value.lower():
                                            element_obj = wait.until(
                                                EC.visibility_of_element_located((by, locator_value)))
                                        else:
                                            element_obj = wait.until(EC.element_to_be_clickable((by, locator_value)))
                                    else:
                                        raise
                            else:
                                raise

                elif step_data['action_type'] == 'fill':
                    # 先定位元素（动态自愈定位：失败则交由 LLM 兜底重定位一次）
                    try:
                        element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))
                    except TimeoutException:
                        if self._can_self_heal():
                            healed = self._heal_via_llm(
                                driver, element_name, 'input', locator_strategy, locator_value, backups)
                            if healed:
                                locator_strategy, locator_value = healed
                                by = self._by_for_strategy(locator_strategy)
                                element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))
                            else:
                                raise
                        else:
                            raise

                    # 解析输入值中的变量表达式
                    resolved_value = resolve_variables(step_data['input_value'])
                    # 编排凭据注入：登录类输入步骤用真实凭据替换占位值
                    resolved_value = self._inject_login_value(resolved_value, step_data.get('description'))

                    for attempt in range(max_retries):
                        try:
                            element_obj.clear()
                            element_obj.send_keys(resolved_value)
                            step_result['success'] = True

                            # 记录解析后的值（用于调试）
                            if resolved_value != step_data['input_value']:
                                step_result['resolved_value'] = resolved_value
                                logger.info(f"  ✓ 变量解析: {step_data['input_value']} -> {resolved_value}")

                            break
                        except StaleElementReferenceException:
                            if attempt < max_retries - 1:
                                logger.info(f"⚠️  元素过期（Stale Element），正在重试... (尝试 {attempt + 2}/{max_retries})")
                                # 增加等待时间，让页面 DOM 稳定
                                wait_time = 1.0 if attempt == 0 else 1.5
                                logger.info(f"等待 {wait_time}秒 让页面稳定...")
                                time.sleep(wait_time)
                                element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))
                                time.sleep(0.3)  # 确保元素状态稳定
                                logger.info("✓ 元素重新定位成功")
                            else:
                                raise

                elif step_data['action_type'] == 'keyPress':
                    key_value = normalize_key_value(step_data.get('key_value'))
                    keys_seq, _resolved = selenium_keys_for(key_value)
                    element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))

                    for attempt in range(max_retries):
                        try:
                            element_obj.send_keys(*keys_seq)
                            step_result['result'] = key_value
                            step_result['success'] = True
                            break
                        except StaleElementReferenceException:
                            if attempt < max_retries - 1:
                                logger.info(f"⚠️  元素过期（Stale Element），正在重试... (尝试 {attempt + 2}/{max_retries})")
                                time.sleep(1.0 if attempt == 0 else 1.5)
                                element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))
                                time.sleep(0.3)
                            else:
                                raise

                elif step_data['action_type'] == 'getText':
                    # 先定位元素
                    element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))
                    
                    for attempt in range(max_retries):
                        try:
                            text = element_obj.text
                            step_result['result'] = text
                            step_result['success'] = True
                            break
                        except StaleElementReferenceException:
                            if attempt < max_retries - 1:
                                logger.info(f"⚠️  元素过期（Stale Element），正在重试... (尝试 {attempt + 2}/{max_retries})")
                                # 增加等待时间，让页面 DOM 稳定
                                wait_time = 1.0 if attempt == 0 else 1.5
                                logger.info(f"等待 {wait_time}秒 让页面稳定...")
                                time.sleep(wait_time)
                                element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))
                                time.sleep(0.3)  # 确保元素状态稳定
                                logger.info("✓ 元素重新定位成功")
                            else:
                                raise

                elif step_data['action_type'] == 'hover':
                    # 先定位元素
                    element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))
                    
                    from selenium.webdriver.common.action_chains import ActionChains
                    for attempt in range(max_retries):
                        try:
                            ActionChains(driver).move_to_element(element_obj).perform()
                            step_result['success'] = True
                            break
                        except StaleElementReferenceException:
                            if attempt < max_retries - 1:
                                logger.info(f"⚠️  元素过期（Stale Element），正在重试... (尝试 {attempt + 2}/{max_retries})")
                                # 增加等待时间，让页面 DOM 稳定
                                wait_time = 1.0 if attempt == 0 else 1.5
                                logger.info(f"等待 {wait_time}秒 让页面稳定...")
                                time.sleep(wait_time)
                                element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))
                                time.sleep(0.3)  # 确保元素状态稳定
                                logger.info("✓ 元素重新定位成功")
                            else:
                                raise

                elif step_data['action_type'] == 'screenshot':
                    screenshot_path = f'screenshots/step_{step_data["step_number"]}.png'
                    driver.save_screenshot(screenshot_path)
                    step_result['screenshot'] = screenshot_path
                    step_result['success'] = True

                elif step_data['action_type'] == 'assert':
                    # 页面级断言（urlContains/urlEquals/textContains 兜底）在 else 分支处理；
                    # 元素级断言先做未绑元素防呆，避免空 locator 直接抛内部异常
                    if step_data['assert_type'] in ('textContains', 'textEquals', 'isVisible', 'exists') \
                            and not locator_value:
                        step_result['error'] = (
                            '✗ 断言步骤未绑定元素：请在元素库绑定元素，'
                            '或改用页面级断言（urlContains / pageContains）')
                    else:
                        # 先定位元素
                        element_obj = wait.until(EC.presence_of_element_located((by, locator_value)))

                        # 解析断言值中的变量
                        resolved_assert_value = resolve_variables(step_data['assert_value'])
                        if resolved_assert_value != step_data['assert_value']:
                            logger.info(f"  ✓ 断言变量解析: {step_data['assert_value']} -> {resolved_assert_value}")

                        if step_data['assert_type'] == 'textContains':
                            text = element_obj.text
                            if resolved_assert_value in text:
                                step_result['success'] = True
                            else:
                                step_result['error'] = format_assert_failure(
                                    'textContains', resolved_assert_value, text,
                                    original_value=step_data['assert_value'])
                        elif step_data['assert_type'] == 'textEquals':
                            text = element_obj.text
                            if text == resolved_assert_value:
                                step_result['success'] = True
                            else:
                                step_result['error'] = format_assert_failure(
                                    'textEquals', resolved_assert_value, text,
                                    original_value=step_data['assert_value'])
                        elif step_data['assert_type'] == 'isVisible':
                            is_visible = element_obj.is_displayed()
                            step_result['success'] = is_visible
                            if not is_visible:
                                step_result['error'] = format_assert_failure(
                                    'isVisible', element_name, element_name=element_name)
                        elif step_data['assert_type'] == 'exists':
                            # 元素已经找到，说明存在
                            step_result['success'] = True

                elif step_data['action_type'] == 'clearStorage':
                    driver.delete_all_cookies()
                    driver.execute_script(
                        "window.localStorage.clear(); window.sessionStorage.clear();")
                    step_result['success'] = True
                    logger.info('  ✓ 已清除 cookie 与本地/会话存储')

            else:
                if step_data['action_type'] == 'wait':
                    wait_ms = int(step_data.get('wait_time') or 0)
                    if wait_ms > 30000:
                        logger.info(f'  ⚠ 等待时长 {wait_ms}ms 超过 30s 上限，已截断为 30000ms')
                        wait_ms = 30000
                    time.sleep(wait_ms / 1000)
                    step_result['success'] = True

                elif step_data['action_type'] == 'clearStorage':
                    driver.delete_all_cookies()
                    driver.execute_script(
                        "window.localStorage.clear(); window.sessionStorage.clear();")
                    step_result['success'] = True
                    logger.info('  ✓ 已清除 cookie 与本地/会话存储')

                elif step_data['action_type'] == 'assert':
                    # URL 断言不需要元素
                    resolved_assert_value = resolve_variables(step_data['assert_value'])
                    if resolved_assert_value != step_data['assert_value']:
                        logger.info(f"  ✓ URL断言变量解析: {step_data['assert_value']} -> {resolved_assert_value}")

                    current_url = driver.current_url
                    if step_data['assert_type'] == 'urlContains':
                        # URL 或页面标题包含期望值（与 Playwright 分支语义一致）
                        try:
                            current_title = driver.title or ''
                        except Exception:
                            current_title = ''
                        if resolved_assert_value in current_url or resolved_assert_value in current_title:
                            step_result['success'] = True
                        else:
                            step_result['error'] = format_assert_failure(
                                'urlContains', resolved_assert_value,
                                f'{current_url} / {current_title}',
                                original_value=step_data['assert_value'])
                    elif step_data['assert_type'] == 'urlEquals':
                        if current_url == resolved_assert_value:
                            step_result['success'] = True
                        else:
                            step_result['error'] = format_assert_failure(
                                'urlEquals', resolved_assert_value, current_url,
                                original_value=step_data['assert_value'])
                    elif step_data['assert_type'] == 'textContains':
                        # Selenium 分支同样支持文本断言（URL 兜底）
                        body_text = ''
                        try:
                            body_text = driver.find_element(By.TAG_NAME, 'body').text or ''
                        except Exception as body_err:
                            logger.info(f"  ⚠️ 读取页面文本失败: {str(body_err)[:80]}")
                        if resolved_assert_value in body_text:
                            step_result['success'] = True
                        elif resolved_assert_value in current_url:
                            logger.info("  ✓ 页面文本未命中，但当前 URL 包含期望值（跳转断言兜底）")
                            step_result['success'] = True
                        else:
                            step_result['error'] = format_assert_failure(
                                'textContains', resolved_assert_value,
                                body_text[:200] or '(页面文本为空)',
                                original_value=step_data['assert_value'])
                    else:
                        step_result['error'] = f"✗ 不支持的URL断言类型: {step_data['assert_type']}"

                elif step_data['action_type'] == 'switchTab':
                    # Selenium 切换标签页逻辑
                    try:
                        # 获取当前所有窗口句柄
                        handles = driver.window_handles

                        # 简单的策略：切换到最后一个窗口（通常是新打开的）
                        # 如果指定了索引，则切换到指定索引
                        target_index = -1
                        if step_data.get('input_value') and str(step_data['input_value']).isdigit():
                            target_index = int(step_data['input_value'])

                        if target_index >= 0 and target_index < len(handles):
                            driver.switch_to.window(handles[target_index])
                        else:
                            driver.switch_to.window(handles[-1])

                        step_result['success'] = True
                        logger.info(f"✓ Selenium 切换标签页成功 (Handle Count: {len(handles)})")
                    except Exception as e:
                        step_result['error'] = f"切换标签页失败: {str(e)}"
                        step_result['success'] = False

        except TimeoutException as e:
            # 格式化为详细的错误信息，与selenium_engine.py保持一致
            execution_time = round(time.time() - start_time, 2)
            element_name = step_data['element'].get('name', '未知元素') if step_data.get('element') else '页面'
            locator_info = f"{step_data['element']['locator_strategy']}={step_data['element']['locator_value']}" if step_data.get(
                'element') else '无'

            # 获取超时设置（从element或step）
            timeout_seconds = 10  # 默认值
            if step_data.get('element') and step_data['element'].get('wait_timeout'):
                timeout_seconds = step_data['element']['wait_timeout']
            elif step_data.get('wait_time'):
                timeout_seconds = step_data['wait_time'] / 1000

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
                logger.debug("提取等待条件详情失败: %s", e)

            # 5. 如果仍然没有有用信息，提供操作类型相关的提示
            if len(error_parts) == 0 or (len(error_parts) == 1 and 'TimeoutException' in error_parts[0]):
                # 添加操作相关的上下文
                action_type_str = step_data.get('action_type', '') if isinstance(step_data, dict) else ''
                if action_type_str == 'click':
                    error_parts.append(f"等待元素可点击失败（超时{timeout_seconds}秒）")
                elif action_type_str == 'fill':
                    error_parts.append(f"等待输入框可用失败（超时{timeout_seconds}秒）")
                elif action_type_str == 'waitFor':
                    error_parts.append(f"等待元素出现失败（超时{timeout_seconds}秒）")

            # 合并所有错误信息
            error_msg = '\n'.join(error_parts)

            log = f"✗ 操作超时\n"
            log += f"  - 元素: '{element_name}'\n"
            log += f"  - 定位器: {locator_info}\n"
            log += f"  - 超时设置: {timeout_seconds}秒\n"
            log += f"  - 实际用时: {execution_time}秒\n"
            log += f"  - 错误详情: {error_msg}"
            step_result['error'] = log

        except Exception as e:
            # 格式化为详细的错误信息，与selenium_engine.py保持一致
            execution_time = round(time.time() - start_time, 2)
            element_name = step_data['element'].get('name', '未知元素') if step_data.get('element') else '页面'
            locator_info = f"{step_data['element']['locator_strategy']}={step_data['element']['locator_value']}" if step_data.get(
                'element') else '无'

            # 提取详细的错误信息（改进版 - 添加调试日志）
            error_type = type(e).__name__
            error_msg = ""

            # 🔍 调试：打印异常对象的所有信息
            logger.info("=" * 60)
            logger.info("🔍 Selenium 异常调试信息 (test_executor):")
            logger.info(f"  异常类型: {error_type}")
            logger.info(f"  str(e): {repr(str(e))}")
            logger.info(f"  hasattr msg: {hasattr(e, 'msg')}")
            if hasattr(e, 'msg'):
                logger.info(f"  e.msg 值: {repr(e.msg)}")
                logger.info(f"  e.msg 类型: {type(e.msg)}")
            logger.info(f"  hasattr args: {hasattr(e, 'args')}")
            if hasattr(e, 'args'):
                logger.info(f"  e.args 长度: {len(e.args)}")
                logger.info(f"  e.args 内容: {e.args}")
            logger.info(f"  hasattr stacktrace: {hasattr(e, 'stacktrace')}")
            if hasattr(e, 'stacktrace'):
                logger.info(f"  e.stacktrace 前200字符: {str(e.stacktrace)[:200]}")
            logger.info(f"  dir(e): {[attr for attr in dir(e) if not attr.startswith('_')]}")
            logger.info("=" * 60)

            # 定义无意义的错误信息列表
            meaningless_messages = ['', 'Message', 'Message:', 'Message: ', 'Message:\n']

            # 尝试提取更详细的 Selenium 异常信息（使用优先级策略）
            try:
                # 优先级1: 从 msg 属性获取（Selenium 异常的主要信息源）
                if hasattr(e, 'msg') and e.msg:
                    temp = str(e.msg).strip()
                    if temp not in meaningless_messages:
                        error_msg = temp
                        logger.info(f"✓ 从 e.msg 提取到错误: {error_msg[:100]}")

                # 优先级2: 从 args 获取
                if not error_msg and hasattr(e, 'args') and len(e.args) > 0 and e.args[0]:
                    temp = str(e.args[0]).strip()
                    if temp not in meaningless_messages:
                        error_msg = temp
                        logger.info(f"✓ 从 e.args[0] 提取到错误: {error_msg[:100]}")

                # 优先级3: 使用 str(e)，但排除无意义的值
                if not error_msg:
                    temp = str(e).strip()
                    if temp not in meaningless_messages:
                        error_msg = temp
                        logger.info(f"✓ 从 str(e) 提取到错误: {error_msg[:100]}")

                # 优先级4: 从 stacktrace 提取
                if not error_msg and hasattr(e, 'stacktrace') and e.stacktrace:
                    error_msg = f"详细堆栈:\n{e.stacktrace[:300]}"
                    logger.info("✓ 从 e.stacktrace 提取到错误")

                # 优先级5: 从 __dict__ 提取有用信息
                if not error_msg and hasattr(e, '__dict__'):
                    useful_attrs = {k: v for k, v in e.__dict__.items()
                                    if
                                    v is not None and not k.startswith('_') and k not in ['msg', 'args', 'stacktrace']}
                    if useful_attrs:
                        error_msg = f"异常属性: {useful_attrs}"
                        logger.info("✓ 从 e.__dict__ 提取到错误")

                # 如果还是没有，使用默认信息
                if not error_msg:
                    error_msg = f"未知错误 (异常类型: {error_type})"
                    logger.info("⚠️ 无法提取任何有用信息，使用默认错误消息")

            except Exception as extract_error:
                logger.info(f"⚠️  提取错误信息时出错: {extract_error}")
                error_msg = f"无法提取详细错误信息 (异常类型: {error_type})"

            # 添加异常类型前缀（如果还没有）
            if error_type not in error_msg and error_type != 'Exception':
                error_msg = f"{error_type}: {error_msg}"

            log = f"✗ 执行失败\n"
            log += f"  - 元素: '{element_name}'\n"
            log += f"  - 定位器: {locator_info}\n"
            log += f"  - 执行时间: {execution_time}秒\n"
            log += f"  - 错误: {error_msg}"
            step_result['error'] = log

            # 打印详细日志便于调试
            logger.info("❌ Selenium 步骤执行失败:")
            logger.info(f"   异常类型: {error_type}")
            logger.info(f"   错误信息: {error_msg[:500]}")  # 限制长度避免刷屏

        return step_result
