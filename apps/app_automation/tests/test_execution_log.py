# -*- coding: utf-8 -*-
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone

from apps.app_automation.models import (
    AppDevice,
    AppExecutionLog,
    AppTestCase,
    AppTestExecution,
)
from apps.projects.models import Project
from apps.app_automation.runners.ui_flow_runner import UiFlowRunner


User = get_user_model()


class AppExecutionLogTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='app_tester', password='secret123')
        self.project = Project.objects.create(
            name='App Project',
            status='active',
            category='app',
            owner=self.user,
        )
        self.device = AppDevice.objects.create(
            device_id='test-device-001',
            name='Test Device',
            status='AVAILABLE',
        )
        self.test_case = AppTestCase.objects.create(
            project=self.project,
            name='Login Flow',
            ui_flow=[
                {'type': 'click', 'name': '同意协议'},
                {'type': 'input', 'name': '输入账号'},
            ],
            created_by=self.user,
        )
        self.execution = AppTestExecution.objects.create(
            test_case=self.test_case,
            device=self.device,
            user=self.user,
            status='running',
            started_at=timezone.now(),
        )

    def test_default_log_callback_creates_db_record(self):
        runner = UiFlowRunner(execution_id=self.execution.id)
        runner._default_log_callback(
            level='INFO',
            step_name='点击登录按钮',
            step_index=1,
            message='步骤执行成功',
        )
        log = AppExecutionLog.objects.first()
        self.assertIsNotNone(log)
        self.assertEqual(log.execution_id, self.execution.id)
        self.assertEqual(log.level, 'INFO')
        self.assertEqual(log.step_name, '点击登录按钮')
        self.assertEqual(log.step_index, 1)
        self.assertEqual(log.message, '步骤执行成功')

    def test_custom_log_callback_overrides_default(self):
        calls = []

        def custom_callback(level, step_name, step_index, message, screenshot=None, extra=None):
            calls.append({
                'level': level,
                'step_name': step_name,
                'step_index': step_index,
                'message': message,
                'screenshot': screenshot,
                'extra': extra,
            })

        runner = UiFlowRunner(
            execution_id=self.execution.id,
            log_callback=custom_callback,
        )
        runner.log_callback('ERROR', '断言失败', 2, '未找到元素', screenshot='x.png', extra={'a': 1})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['level'], 'ERROR')
        self.assertEqual(calls[0]['screenshot'], 'x.png')
        self.assertEqual(calls[0]['extra'], {'a': 1})
        self.assertEqual(AppExecutionLog.objects.count(), 0)

    def test_run_logs_step_success(self):
        runner = UiFlowRunner(execution_id=self.execution.id, username='app_tester')
        with patch.object(runner, '_execute_step') as mock_execute:
            result = runner.run([
                {'type': 'click', 'name': '同意协议'},
                {'type': 'input', 'name': '输入账号'},
            ])
        self.assertEqual(result['passed'], 2)
        self.assertEqual(result['failed'], 0)
        logs = list(AppExecutionLog.objects.filter(execution=self.execution).order_by('id'))
        # 每个步骤产生开始+成功两条日志，共4条
        self.assertEqual(len(logs), 4)
        self.assertEqual(logs[0].level, 'INFO')
        self.assertIn('开始执行步骤', logs[0].message)
        self.assertEqual(logs[1].level, 'INFO')
        self.assertEqual(logs[1].message, '步骤执行成功')

    def test_run_logs_step_failure(self):
        runner = UiFlowRunner(execution_id=self.execution.id, username='app_tester')
        with patch.object(runner, '_execute_step') as mock_execute, \
             patch.object(runner, '_capture_screenshot', return_value=None):
            mock_execute.side_effect = ValueError('元素不存在')
            with self.assertRaises(ValueError):
                runner.run(
                    [{'type': 'click', 'name': '登录按钮'}],
                    runtime={'stop_on_error': True},
                )

        error_logs = AppExecutionLog.objects.filter(execution=self.execution, level='ERROR')
        self.assertEqual(error_logs.count(), 1)
        log = error_logs.first()
        self.assertIn('元素不存在', log.message)
        self.assertEqual(log.step_name, '登录按钮')
        self.assertEqual(log.step_index, 1)


class ExecutionLogApiTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='log_api_user', password='secret123')
        self.client = Client()
        self.client.force_login(self.user)
        self.project = Project.objects.create(
            name='API Project',
            status='active',
            category='app',
            owner=self.user,
        )
        self.device = AppDevice.objects.create(device_id='api-device', status='AVAILABLE')
        self.test_case = AppTestCase.objects.create(
            project=self.project,
            name='API Case',
            created_by=self.user,
        )
        self.execution = AppTestExecution.objects.create(
            test_case=self.test_case,
            device=self.device,
            user=self.user,
            status='completed',
        )
        AppExecutionLog.objects.create(
            execution=self.execution,
            level='INFO',
            step_name='步骤1',
            step_index=1,
            message='开始',
        )
        AppExecutionLog.objects.create(
            execution=self.execution,
            level='ERROR',
            step_name='步骤2',
            step_index=2,
            message='失败',
        )
        self.url = reverse('app-execution-logs', kwargs={'pk': self.execution.id})

    def test_logs_api_returns_all_logs(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['count'], 2)

    def test_logs_api_filter_by_level(self):
        response = self.client.get(self.url, {'level': 'ERROR'})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['results'][0]['level'], 'ERROR')

    def test_logs_api_filter_by_step_index(self):
        response = self.client.get(self.url, {'step_index': 1})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['results'][0]['step_index'], 1)
