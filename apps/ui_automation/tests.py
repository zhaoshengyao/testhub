"""
T3 — UI Allure 报告单元测试

覆盖：
- UIAllureReportGenerator: 结果 JSON 生成、步骤规范化、截图附件、HTML 报告（降级）、report_url
- TestExecutor._write_allure_case_result: 步骤提取、截图附件处理
- API: generate_allure_report action（通过 result_data 重建报告）
"""

import json
import os
import tempfile
import shutil
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model

from apps.projects.models import Project
from apps.ui_automation.models import (
    TestSuite, TestExecution, TestCase as UITestCase,
    TestCaseStep, TestCaseExecution, Element, LocatorStrategy
)
from apps.ui_automation.test_executor import TestExecutor

User = get_user_model()


class AllureReportGeneratorTestCase(TestCase):
    """UIAllureReportGenerator 核心功能测试"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.execution_id = 42
        from apps.ui_automation.allure_report import UIAllureReportGenerator
        self.generator = UIAllureReportGenerator(
            execution_id=self.execution_id,
            output_dir=self.tmpdir,
        )

    def tearDown(self):
        if os.path.isdir(self.tmpdir):
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    # ---------- write_case_result ----------

    def test_write_case_result_creates_valid_json(self):
        path = self.generator.write_case_result(
            case_name="登录成功",
            status="passed",
            steps=[
                {"name": "打开首页", "status": "passed", "start": 1000, "stop": 2000},
                {"name": "输入用户名", "status": "passed", "start": 2000, "stop": 3000},
            ],
        )
        self.assertTrue(os.path.exists(path))
        self.assertTrue(path.endswith("-result.json"))

        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        self.assertEqual(data["name"], "登录成功")
        self.assertEqual(data["status"], "passed")
        self.assertEqual(data["stage"], "finished")
        self.assertIn("uuid", data)
        self.assertIn("historyId", data)
        self.assertEqual(len(data["steps"]), 2)
        self.assertEqual(data["steps"][0]["name"], "打开首页")
        self.assertEqual(data["steps"][1]["status"], "passed")

    def test_write_case_result_failed_status(self):
        path = self.generator.write_case_result(
            case_name="登录失败",
            status="failed",
            description="测试登录异常流程",
        )
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["status"], "failed")
        self.assertEqual(data["description"], "测试登录异常流程")
        self.assertEqual(data["steps"], [])

    def test_write_case_result_skipped(self):
        path = self.generator.write_case_result(
            case_name="跳过用例", status="skipped",
        )
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["status"], "skipped")

    def test_write_case_result_with_labels(self):
        path = self.generator.write_case_result(
            case_name="标签测试",
            status="passed",
            labels=[{"name": "feature", "value": "登录"}, {"name": "severity", "value": "critical"}],
        )
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        # 检查 labels 包含自定义 + 默认
        labels_by_name = {lb["name"]: lb["value"] for lb in data["labels"]}
        self.assertIn("feature", labels_by_name)
        self.assertEqual(labels_by_name["feature"], "登录")
        self.assertIn("language", labels_by_name)
        self.assertIn("framework", labels_by_name)

    def test_write_case_result_counts(self):
        self.assertEqual(self.generator.case_count, 0)
        self.generator.write_case_result("A", "passed")
        self.assertEqual(self.generator.case_count, 1)
        self.assertEqual(self.generator.passed, 1)
        self.assertEqual(self.generator.failed, 0)

        self.generator.write_case_result("B", "failed")
        self.assertEqual(self.generator.case_count, 2)
        self.assertEqual(self.generator.passed, 1)
        self.assertEqual(self.generator.failed, 1)

    # ---------- copy_attachment ----------

    def test_copy_attachment(self):
        # 创建临时图片
        img_path = os.path.join(self.tmpdir, "test.png")
        with open(img_path, "wb") as f:
            f.write(b"fake-png-data")

        dest_name = self.generator.copy_attachment(img_path)
        self.assertIsNotNone(dest_name)
        self.assertTrue(dest_name.endswith(".png"))
        dest_path = os.path.join(self.generator.results_dir, dest_name)
        self.assertTrue(os.path.exists(dest_path))

    def test_copy_attachment_nonexistent(self):
        dest = self.generator.copy_attachment("/nonexistent/path.png")
        self.assertIsNone(dest)

    def test_build_attachment_entry_png(self):
        entry = self.generator.build_attachment_entry("screenshot.png", "失败截图")
        self.assertEqual(entry["name"], "失败截图")
        self.assertEqual(entry["type"], "image/png")
        self.assertEqual(entry["source"], "screenshot.png")

    def test_build_attachment_entry_jpg(self):
        entry = self.generator.build_attachment_entry("capture.jpg", "截图")
        self.assertEqual(entry["type"], "image/jpeg")

    def test_build_attachment_entry_unknown_ext(self):
        entry = self.generator.build_attachment_entry("log.xyz")
        self.assertEqual(entry["type"], "application/octet-stream")

    # ---------- HTML 报告 ----------

    @patch("apps.ui_automation.allure_report.subprocess.run")
    @patch("apps.ui_automation.allure_report.UIAllureReportGenerator._check_java")
    @patch("apps.ui_automation.allure_report.UIAllureReportGenerator._find_allure_cmd")
    def test_generate_html_fallback_when_no_allure(self, mock_find, mock_java, mock_run):
        """无 Allure CLI 时生成降级 HTML 报告"""
        mock_find.return_value = None
        mock_java.return_value = False

        # 生成一些 result
        self.generator.write_case_result("Test A", "passed")
        self.generator.write_case_result("Test B", "failed")

        html_path = self.generator.generate_html()
        self.assertTrue(os.path.exists(html_path))
        self.assertTrue(html_path.endswith("index.html"))

        # 验证 HTML 包含测试用例信息
        with open(html_path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("Test A", content)
        self.assertIn("Test B", content)
        self.assertIn("通过", content)

    @patch("apps.ui_automation.allure_report.subprocess.run")
    @patch("apps.ui_automation.allure_report.UIAllureReportGenerator._check_java")
    @patch("apps.ui_automation.allure_report.UIAllureReportGenerator._find_allure_cmd")
    def test_generate_html_with_allure(self, mock_find, mock_java, mock_run):
        """有 Allure CLI 时调用 CLI 生成 HTML"""
        mock_cmd = tempfile.NamedTemporaryFile(delete=False, suffix=".bat" if os.name == "nt" else "")
        mock_cmd.close()
        mock_find.return_value = mock_cmd.name
        mock_java.return_value = True

        # 模拟成功返回
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        self.generator.write_case_result("Test", "passed")
        html_path = self.generator.generate_html()

        # 验证 CLI 被调用
        self.assertTrue(mock_run.called)
        args = mock_run.call_args[0][0]
        self.assertIn("generate", args)

        os.unlink(mock_cmd.name)

    @patch("apps.ui_automation.allure_report.subprocess.run")
    @patch("apps.ui_automation.allure_report.UIAllureReportGenerator._check_java")
    @patch("apps.ui_automation.allure_report.UIAllureReportGenerator._find_allure_cmd")
    def test_generate_html_cli_failure_falls_back(self, mock_find, mock_java, mock_run):
        """CLI 失败时降级为简单报告"""
        mock_cmd = tempfile.NamedTemporaryFile(delete=False, suffix=".bat" if os.name == "nt" else "")
        mock_cmd.close()
        mock_find.return_value = mock_cmd.name
        mock_java.return_value = True

        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stderr = "Allure error"
        mock_run.return_value = mock_result

        self.generator.write_case_result("Test", "failed")
        html_path = self.generator.generate_html()
        self.assertTrue(os.path.exists(html_path))
        self.assertIn("Test", open(html_path, "r", encoding="utf-8").read())

        os.unlink(mock_cmd.name)

    # ---------- report_url ----------

    @patch("apps.ui_automation.allure_report.UIAllureReportGenerator._check_java")
    @patch("apps.ui_automation.allure_report.UIAllureReportGenerator._find_allure_cmd")
    def test_get_report_url(self, mock_find, mock_java):
        """report_url 返回逻辑标识（实际访问经签名端点，不暴露 media 路径）"""
        mock_find.return_value = None
        mock_java.return_value = False

        out_dir = os.path.join(self.tmpdir, "ui-automation", "allure-reports", f"execution_{self.execution_id}")
        report_dir = os.path.join(out_dir, "report")
        os.makedirs(report_dir, exist_ok=True)
        with open(os.path.join(report_dir, "index.html"), "w") as f:
            f.write("<p>test</p>")

        from apps.ui_automation.allure_report import UIAllureReportGenerator
        gen = UIAllureReportGenerator(execution_id=self.execution_id, output_dir=out_dir)
        url = gen.get_report_url()
        self.assertEqual(url, f"execution_{self.execution_id}")


class TestExecutorAllureHelperTestCase(TestCase):
    """TestExecutor Allure helper 方法测试"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        from apps.ui_automation.allure_report import UIAllureReportGenerator
        self.generator = UIAllureReportGenerator(execution_id=99, output_dir=self.tmpdir)
        self.executor = TestExecutor(test_suite=None, engine='playwright')

    def tearDown(self):
        if os.path.isdir(self.tmpdir):
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_write_allure_with_passed_case(self):
        """_write_allure_case_result 处理通过的用例"""
        case_result = {
            "test_case_name": "搜索测试",
            "status": "passed",
            "steps": [
                {"description": "输入关键词", "status": "passed", "action_type": "fill"},
                {"description": "点击搜索", "status": "passed", "action_type": "click"},
            ],
            "screenshots": [],
        }
        self.executor._write_allure_case_result(self.generator, case_result)

        self.assertEqual(self.generator.case_count, 1)
        self.assertEqual(self.generator.passed, 1)

        # 验证 JSON 文件已生成
        files = os.listdir(self.generator.results_dir)
        result_files = [f for f in files if f.endswith("-result.json")]
        self.assertEqual(len(result_files), 1)

        with open(os.path.join(self.generator.results_dir, result_files[0]), "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["name"], "搜索测试")
        self.assertEqual(data["status"], "passed")
        self.assertEqual(len(data["steps"]), 2)
        self.assertEqual(data["steps"][0]["name"], "输入关键词")

    def test_write_allure_with_failed_case(self):
        """_write_allure_case_result 处理失败的用例"""
        case_result = {
            "test_case_name": "表单提交失败",
            "status": "failed",
            "steps": [
                {"description": "点击提交", "status": "passed", "action_type": "click"},
                {"description": "验证提示", "status": "failed", "action_type": "assert"},
            ],
            "error": "验证失败：期望值不匹配",
            "screenshots": [],
        }
        self.executor._write_allure_case_result(self.generator, case_result)

        self.assertEqual(self.generator.case_count, 1)
        self.assertEqual(self.generator.failed, 1)

    def test_write_allure_step_missing_description(self):
        """步骤缺少 description 时使用 action_type"""
        case_result = {
            "test_case_name": "无描述步骤测试",
            "status": "passed",
            "steps": [
                {"action_type": "click", "status": "passed"},
                {"action_type": "screenshot", "status": "passed", "description": ""},
            ],
            "screenshots": [],
        }
        self.executor._write_allure_case_result(self.generator, case_result)

        files = [f for f in os.listdir(self.generator.results_dir) if f.endswith("-result.json")]
        with open(os.path.join(self.generator.results_dir, files[0]), "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertTrue(data["steps"][0]["name"])  # 不为空

    def test_write_allure_with_screenshots(self):
        """包含截图时正确复制并创建附件"""
        # 创建临时截图
        screenshot_path = os.path.join(self.tmpdir, "fail_screenshot.png")
        with open(screenshot_path, "wb") as f:
            f.write(b"fake-png")

        case_result = {
            "test_case_name": "截图测试",
            "status": "failed",
            "steps": [{"description": "点击", "status": "passed", "action_type": "click"}],
            "screenshots": [screenshot_path],
        }
        self.executor._write_allure_case_result(self.generator, case_result)

        files = [f for f in os.listdir(self.generator.results_dir) if f.endswith("-result.json")]
        with open(os.path.join(self.generator.results_dir, files[0]), "r", encoding="utf-8") as f:
            data = json.load(f)

        # 验证附件
        self.assertEqual(len(data["attachments"]), 1)
        self.assertEqual(data["attachments"][0]["type"], "image/png")
        self.assertEqual(data["attachments"][0]["name"], "截图")

    def test_generate_allure_report_exception_handled(self):
        """_generate_allure_report 异常不中断执行"""
        from apps.ui_automation.allure_report import UIAllureReportGenerator

        class BrokenGenerator(UIAllureReportGenerator):
            def generate_html(self):
                raise RuntimeError("Simulated failure")

        broken = BrokenGenerator(execution_id=999, output_dir=self.tmpdir)
        # 模拟 execution
        self.executor.execution = MagicMock()
        self.executor._generate_allure_report(broken)
        # execution.report_url 不会被设置（因为异常被捕获了）
        self.executor.execution.save.assert_not_called()


class AllureReportApiTestCase(TestCase):
    """Allure 报告 API 端点测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='allureuser', password='testpass123')
        self.project = Project.objects.create(
            name='Allure Project',
            category='ui',
            status='active',
            ui_base_url='https://example.com',
            owner=self.user,
        )
        self.suite = TestSuite.objects.create(
            project=self.project,
            name='Allure Suite',
        )
        # 创建 TestExecution 带 result_data
        self.execution = TestExecution.objects.create(
            project=self.project,
            test_suite=self.suite,
            status='FAILED',
            engine='playwright',
            browser='chrome',
            executed_by=self.user,
            total_cases=2,
            passed_cases=1,
            failed_cases=1,
            result_data={
                "test_cases": [
                    {
                        "test_case_id": 1,
                        "test_case_name": "登录成功",
                        "status": "passed",
                        "steps": [
                            {"description": "打开首页", "status": "passed", "action_type": "navigate"},
                            {"description": "输入用户名", "status": "passed", "action_type": "fill"},
                        ],
                        "screenshots": [],
                    },
                    {
                        "test_case_id": 2,
                        "test_case_name": "登录失败",
                        "status": "failed",
                        "steps": [
                            {"description": "输入错误密码", "status": "passed", "action_type": "fill"},
                            {"description": "验证提示", "status": "failed", "action_type": "assert"},
                        ],
                        "screenshots": [],
                    },
                ],
                "summary": {"total": 2, "passed": 1, "failed": 1},
            },
        )

    def test_generate_allure_report_api(self):
        """API 端点生成 Allure 报告（降级模式）"""
        import tempfile
        import shutil

        tmp_media = tempfile.mkdtemp(prefix="testhub_media_")

        try:
            with override_settings(REPORTS_ROOT=tmp_media):
                client = self.client_class()
                client.force_login(self.user)

                response = client.post(
                    f'/api/ui-automation/test-executions/{self.execution.id}/generate-allure-report/'
                )
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertTrue(data["success"])
                self.assertIn("report_url", data)
                # report_url 应为经签名端点访问的 URL（不再暴露 media 路径）
                self.assertIn("token=", data["report_url"])
                self.assertIn("/ui-automation/test-executions/", data["report_url"])

                # 验证数据库中的 report_url 已更新
                self.execution.refresh_from_db()
                self.assertTrue(self.execution.report_url)

        finally:
            shutil.rmtree(tmp_media, ignore_errors=True)

    def test_generate_allure_report_no_result_data(self):
        """无 result_data 时返回 400"""
        empty_exec = TestExecution.objects.create(
            project=self.project,
            test_suite=self.suite,
            status='FAILED',
            engine='playwright',
            executed_by=self.user,
            result_data={},
        )

        client = self.client_class()
        client.force_login(self.user)

        response = client.post(
            f'/api/ui-automation/test-executions/{empty_exec.id}/generate-allure-report/'
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])

    def test_report_endpoint_requires_token(self):
        """报告端点无 token 返回 403，带有效 token 返回 200 并注入 token。"""
        import tempfile
        import shutil

        tmp = tempfile.mkdtemp(prefix="testhub_rep_")
        try:
            with override_settings(REPORTS_ROOT=tmp):
                client = self.client_class()
                client.force_login(self.user)

                # 先生成报告（写入 REPORTS_ROOT 覆盖目录）
                client.post(
                    f'/api/ui-automation/test-executions/{self.execution.id}/generate-allure-report/'
                )

                # 无 token：拒绝
                resp_no = client.get(
                    f'/api/ui-automation/test-executions/{self.execution.id}/report/'
                )
                self.assertEqual(resp_no.status_code, 403)

                # 带 token：放行，index.html 注入 window.__REPORT_TOKEN__
                from apps.core.security import sign_report_token
                token = sign_report_token(self.execution.id, scope='ui')
                resp_ok = client.get(
                    f'/api/ui-automation/test-executions/{self.execution.id}/report/?token={token}'
                )
                self.assertEqual(resp_ok.status_code, 200)
                self.assertIn("window.__REPORT_TOKEN__", resp_ok.content.decode("utf-8"))

                # 目录穿越被拒绝
                resp_trav = client.get(
                    f'/api/ui-automation/test-executions/{self.execution.id}/report/../../settings.py?token={token}'
                )
                self.assertEqual(resp_trav.status_code, 404)

        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class KeyPressStepTestCase(TestCase):
    """keyPress 动作（键盘录制/回放）单元测试。

    背景：登录常用「输入账号密码后直接敲 Enter」，此前录制器只监听 click/input/change，
    导致这一步丢失、后续步骤整体错位（点菜单时菜单还没渲染 -> 定位超时）。
    """

    def setUp(self):
        self.user = User.objects.create_user(username='kp_user', password='x')
        self.project = Project.objects.create(
            name='kp_proj', category='ui', status='active', owner=self.user
        )
        self.strategy, _ = LocatorStrategy.objects.get_or_create(
            name='css', defaults={'description': 'CSS'})
        self.element = Element.objects.create(
            project=self.project, name='密码框', locator_strategy=self.strategy,
            locator_value='input[name="password"]', created_by=self.user,
        )
        self.case = UITestCase.objects.create(
            name='kp_case', project=self.project, created_by=self.user)

    def test_key_press_action_is_registered(self):
        """keyPress 必须在动作类型枚举中，否则前端下拉和校验都取不到。"""
        self.assertIn('keyPress', dict(TestCaseStep.ACTION_TYPE_CHOICES))

    def test_step_persists_key_value(self):
        step = TestCaseStep.objects.create(
            test_case=self.case, step_number=1, action_type='keyPress',
            element=self.element, key_value='Enter', description='按下 Enter')
        step.refresh_from_db()
        self.assertEqual(step.action_type, 'keyPress')
        self.assertEqual(step.key_value, 'Enter')

    def test_prepare_steps_data_passes_key_value(self):
        """回放前的数据准备必须透传 key_value，否则引擎拿不到按键。"""
        from apps.ui_automation.execution_orchestrator import prepare_steps_data
        TestCaseStep.objects.create(
            test_case=self.case, step_number=1, action_type='keyPress',
            element=self.element, key_value='Enter')
        data = prepare_steps_data(self.case)
        self.assertEqual(data[0]['key_value'], 'Enter')
        self.assertEqual(data[0]['action_type'], 'keyPress')

    def test_recording_event_type_registered(self):
        from apps.ui_automation.models import RecordingEvent
        self.assertIn('key_press', dict(RecordingEvent.EVENT_TYPE_CHOICES))

    def test_recorder_script_listens_keydown(self):
        """录制脚本必须监听 keydown 并过滤浏览器隐式提交的合成 click。"""
        from apps.ui_automation.recording_engine import RECORDER_INIT_SCRIPT
        self.assertIn("addEventListener('keydown'", RECORDER_INIT_SCRIPT)
        self.assertIn('key_press', RECORDER_INIT_SCRIPT)
        self.assertIn('flushPendingInputs', RECORDER_INIT_SCRIPT)
        self.assertIn('e.detail === 0', RECORDER_INIT_SCRIPT)

    def test_selenium_keys_mapping(self):
        from apps.ui_automation.step_executor_utils import selenium_keys_for, normalize_key_value
        from selenium.webdriver.common.keys import Keys
        self.assertEqual(normalize_key_value(''), 'Enter')
        self.assertEqual(normalize_key_value(None, default='Escape'), 'Escape')
        seq, ok = selenium_keys_for('Enter')
        self.assertTrue(ok)
        self.assertEqual(seq, [Keys.ENTER])
        seq2, ok2 = selenium_keys_for('Control+Enter')
        self.assertTrue(ok2)
        self.assertEqual(seq2, [Keys.CONTROL, Keys.ENTER])


class LocatorCandidateAsyncTestCase(TestCase):
    """候选定位链回退：异步 count 未 await 的历史 bug 回归。"""

    def test_sync_chooser_ignores_unawaited_coroutine(self):
        """同步版收到协程时按 0 处理，绝不能把协程当成有效匹配数。"""
        from apps.ui_automation.locator_candidates import choose_locator

        async def _fake_count():
            return 1

        def count_fn(s, v):
            if v == '.good':
                return 1
            return _fake_count()  # 模拟忘记 await 的调用

        self.assertEqual(
            choose_locator('css', '.bad', [{'strategy': 'css', 'value': '.good'}], count_fn),
            ('css', '.good'))

    def test_async_chooser_awaits_count(self):
        import asyncio
        from apps.ui_automation.locator_candidates import choose_locator_async

        async def count_fn(s, v):
            return 1 if v == '.good' else 0

        result = asyncio.run(choose_locator_async(
            'css', '.bad', [{'strategy': 'css', 'value': '.good'}], count_fn))
        self.assertEqual(result, ('css', '.good'))

    def test_normalize_count_rejects_non_int(self):
        from apps.ui_automation.locator_candidates import normalize_count
        self.assertEqual(normalize_count(object()), 0)
        self.assertEqual(normalize_count(-3), 0)
        self.assertEqual(normalize_count(2), 2)


class ExecutorStepMethodsIntegrityTestCase(TestCase):
    """回归：execute_step_playwright 曾被误删 def 行（方法体变成上一个方法的死代码），
    编排 UI 执行 125 条用例全部报 AttributeError 失败。守住关键方法不得缺失。"""

    REQUIRED_METHODS = (
        'run', 'run_with_playwright', 'run_with_selenium',
        'execute_test_case_playwright_no_db', 'execute_step_playwright',
        'execute_test_case_selenium_no_db', 'execute_step_selenium',
    )

    def test_executor_exposes_all_step_methods(self):
        from apps.ui_automation.test_executor import TestExecutor
        for name in self.REQUIRED_METHODS:
            attr = getattr(TestExecutor, name, None)
            self.assertIsNotNone(attr, f'TestExecutor 缺少方法 {name}')
            self.assertTrue(callable(attr), f'TestExecutor.{name} 不可调用')


class ElementDuplicatesApiTestCase(TestCase):
    """WP5 元素去重：duplicates 检测 + merge 合并（步骤引用迁移）。"""

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='dup_tester', password='Dup@12345')
        self.client.force_authenticate(self.user)
        self.project = Project.objects.create(
            name='去重项目', owner=self.user)
        self.strategy = LocatorStrategy.objects.first() or \
            LocatorStrategy.objects.create(
                name='CSS选择器', description='css 选择器')
        self.loc = lambda: LocatorStrategy.objects.get(pk=self.strategy.pk)
        # 三条完全相同定位的重复元素 + 一条无关元素
        self.e1 = Element.objects.create(
            project=self.project, name='登录按钮-A', page='login',
            locator_strategy=self.loc(), locator_value='#login-btn',
            usage_count=2)
        self.e2 = Element.objects.create(
            project=self.project, name='登录按钮-B', page='login',
            locator_strategy=self.loc(), locator_value='#login-btn',
            usage_count=1)
        self.e3 = Element.objects.create(
            project=self.project, name='登录按钮-C', page='home',
            locator_strategy=self.loc(), locator_value='#login-btn',
            usage_count=0)
        self.other = Element.objects.create(
            project=self.project, name='搜索框', page='home',
            locator_strategy=self.loc(), locator_value='#search')
        # 两个用例步骤引用 e2（合并后应迁到保留元素）
        case = UITestCase.objects.create(
            project=self.project, name='登录用例', created_by=self.user)
        self.case = case
        TestCaseStep.objects.create(
            test_case=case, step_number=1,
            action_type='click', element=self.e2)
        TestCaseStep.objects.create(
            test_case=case, step_number=2,
            action_type='click', element=self.e2)

    def _merge_url(self):
        return '/api/ui-automation/elements/merge/'

    def _dup_url(self):
        return f'/api/ui-automation/elements/duplicates/?project={self.project.id}'

    def test_duplicates_detects_same_locator_groups(self):
        resp = self.client.get(self._dup_url())
        self.assertEqual(resp.status_code, 200)
        groups = resp.data['groups']
        self.assertEqual(resp.data['total_groups'], 1)
        self.assertEqual(len(groups[0]['members']), 3)
        self.assertEqual(groups[0]['locator_value'], '#login-btn')
        by_name = {m['name']: m for m in groups[0]['members']}
        self.assertEqual(by_name['登录按钮-B']['step_count'], 2)
        self.assertEqual(by_name['登录按钮-C']['step_count'], 0)
        self.assertEqual(groups[0]['total_steps'], 2)

    def test_duplicates_requires_project(self):
        resp = self.client.get('/api/ui-automation/elements/duplicates/')
        self.assertEqual(resp.status_code, 400)

    def test_merge_moves_step_references_and_deletes_duplicates(self):
        resp = self.client.post(self._merge_url(), {
            'primary_id': self.e1.id,
            'duplicate_ids': [self.e2.id, self.e3.id],
        }, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data['merged_count'], 2)
        self.assertEqual(resp.data['moved_steps'], 2)
        self.assertFalse(Element.objects.filter(
            id__in=[self.e2.id, self.e3.id]).exists())
        kept = Element.objects.get(pk=self.e1.id)
        self.assertEqual(kept.usage_count, 3)   # 2 + 1（e3 为 0）
        self.assertTrue(kept.is_unique)
        steps = TestCaseStep.objects.filter(test_case=self.case)
        self.assertEqual(
            list(steps.values_list('element_id', flat=True)),
            [kept.id, kept.id])
        # 合并后不再有重复组
        resp2 = self.client.get(self._dup_url())
        self.assertEqual(resp2.data['total_groups'], 0)

    def test_merge_rejects_primary_in_duplicates(self):
        resp = self.client.post(self._merge_url(), {
            'primary_id': self.e1.id,
            'duplicate_ids': [self.e1.id],
        }, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_merge_rejects_cross_project_duplicate(self):
        other_project = Project.objects.create(name='别的项目', owner=self.user)
        foreign = Element.objects.create(
            project=other_project, name='外部元素', page='x',
            locator_strategy=self.loc(), locator_value='#login-btn')
        resp = self.client.post(self._merge_url(), {
            'primary_id': self.e1.id,
            'duplicate_ids': [foreign.id],
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(Element.objects.filter(pk=foreign.id).exists())
