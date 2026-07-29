# -*- coding: utf-8 -*-
"""
Core 应用测试：统一通知服务
"""
import json
from unittest.mock import patch, MagicMock

from django.test import TestCase
from django.contrib.auth import get_user_model

from apps.core.notification_service import NotificationService
from apps.core.message_templates import MessageTemplates
from apps.core.models import UnifiedNotificationConfig

User = get_user_model()


class NotificationServiceWebhookTest(TestCase):
    """Webhook 发送相关测试"""

    def test_build_webhook_payload_wechat(self):
        payload = NotificationService.build_webhook_payload(
            'wechat', 'hello', title='T', is_success=True
        )
        self.assertEqual(payload['msgtype'], 'markdown')
        self.assertEqual(payload['markdown']['content'], 'hello')

    def test_build_webhook_payload_feishu(self):
        payload = NotificationService.build_webhook_payload(
            'feishu', 'hello', title='T', is_success=False
        )
        self.assertEqual(payload['msg_type'], 'interactive')
        self.assertEqual(payload['card']['header']['template'], 'red')

    def test_build_webhook_payload_dingtalk(self):
        payload = NotificationService.build_webhook_payload(
            'dingtalk', 'hello', title='T', is_success=True
        )
        self.assertEqual(payload['msgtype'], 'markdown')
        self.assertEqual(payload['markdown']['title'], 'T')

    def test_sign_dingtalk_url(self):
        url = 'https://oapi.dingtalk.com/robot/send?access_token=xxx'
        signed = NotificationService._sign_dingtalk_url(url, 'secret')
        self.assertTrue(signed.startswith(url))
        self.assertIn('timestamp=', signed)
        self.assertIn('sign=', signed)

    def test_sign_feishu_payload(self):
        payload = {'msg_type': 'text', 'content': {'text': 'hello'}}
        signed = NotificationService._sign_feishu(payload, 'secret')
        self.assertIn('timestamp', signed)
        self.assertIn('sign', signed)
        self.assertEqual(signed['msg_type'], 'text')

    @patch('apps.core.notification_service.requests.post')
    def test_send_webhook_wechat_success(self, mock_post):
        mock_post.return_value = MagicMock(
            status_code=200, text='ok', raise_for_status=lambda: None
        )
        bot = {'type': 'wechat', 'name': 'wechat-bot', 'webhook_url': 'https://qyapi.weixin.qq.com/xxx'}
        result = NotificationService.send_webhook(bot, 'test message')
        self.assertTrue(result['success'])
        self.assertEqual(result['status_code'], 200)
        self.assertEqual(result['message_data']['msgtype'], 'markdown')
        mock_post.assert_called_once()

    @patch('apps.core.notification_service.requests.post')
    def test_send_webhook_dingtalk_with_secret(self, mock_post):
        mock_post.return_value = MagicMock(
            status_code=200, text='ok', raise_for_status=lambda: None
        )
        bot = {
            'type': 'dingtalk',
            'name': 'ding-bot',
            'webhook_url': 'https://oapi.dingtalk.com/robot/send?access_token=xxx',
            'secret': 'secret'
        }
        result = NotificationService.send_webhook(bot, 'test message')
        self.assertTrue(result['success'])
        self.assertIn('sign', result['signed_url'])

    @patch('apps.core.notification_service.requests.post')
    def test_send_webhook_request_exception(self, mock_post):
        from requests.exceptions import ConnectTimeout
        mock_post.side_effect = ConnectTimeout('timeout')
        bot = {'type': 'wechat', 'name': 'wechat-bot', 'webhook_url': 'https://qyapi.weixin.qq.com/xxx'}
        result = NotificationService.send_webhook(bot, 'test message')
        self.assertFalse(result['success'])
        self.assertIn('timeout', result['error'])

    def test_send_webhook_missing_url(self):
        bot = {'type': 'wechat', 'name': 'wechat-bot'}
        result = NotificationService.send_webhook(bot, 'test')
        self.assertFalse(result['success'])
        self.assertIn('webhook_url', result['error'])

    def test_send_webhook_unsupported_type(self):
        bot = {'type': 'unknown', 'name': 'x-bot', 'webhook_url': 'https://example.com'}
        result = NotificationService.send_webhook(bot, 'test')
        self.assertFalse(result['success'])
        self.assertIn('不支持', result['error'])


class NotificationServiceEmailTest(TestCase):
    """邮件发送相关测试"""

    @patch('apps.core.notification_service.EmailMessage')
    def test_send_email_success(self, mock_email_cls):
        mock_email = MagicMock()
        mock_email_cls.return_value = mock_email
        result = NotificationService.send_email('subject', '<p>body</p>', ['a@example.com'])
        self.assertTrue(result['success'])
        mock_email.send.assert_called_once()
        self.assertEqual(mock_email.content_subtype, 'html')

    def test_send_email_no_recipients(self):
        result = NotificationService.send_email('subject', '<p>body</p>', [])
        self.assertFalse(result['success'])
        self.assertIn('为空', result['error'])

    @patch('apps.core.notification_service.EmailMessage')
    def test_send_email_failure(self, mock_email_cls):
        mock_email = MagicMock()
        mock_email.send.side_effect = Exception('SMTP error')
        mock_email_cls.return_value = mock_email
        result = NotificationService.send_email('subject', '<p>body</p>', ['a@example.com'])
        self.assertFalse(result['success'])
        self.assertIn('SMTP error', result['error'])


class NotificationServiceBotCollectionTest(TestCase):
    """机器人配置读取测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='notifier', password='test')

    def test_get_active_bots_filters_by_scope(self):
        config = UnifiedNotificationConfig.objects.create(
            name='测试配置',
            config_type='webhook_wechat',
            webhook_bots={
                'wechat': {
                    'name': 'wechat',
                    'webhook_url': 'https://qyapi.weixin.qq.com/xxx',
                    'enabled': True,
                    'enable_api_testing': True,
                    'enable_ui_automation': False
                }
            },
            is_active=True,
            created_by=self.user
        )
        api_bots = NotificationService.get_active_bots(scope='api_testing')
        ui_bots = NotificationService.get_active_bots(scope='ui_automation')
        self.assertEqual(len(api_bots), 1)
        self.assertEqual(len(ui_bots), 0)
        config.delete()

    def test_get_active_bots_skips_disabled(self):
        config = UnifiedNotificationConfig.objects.create(
            name='测试配置',
            config_type='webhook_feishu',
            webhook_bots={
                'feishu': {
                    'name': 'feishu',
                    'webhook_url': 'https://open.feishu.cn/xxx',
                    'enabled': False
                }
            },
            is_active=True,
            created_by=self.user
        )
        bots = NotificationService.get_active_bots()
        self.assertEqual(len(bots), 0)
        config.delete()


class MessageTemplatesTest(TestCase):
    """消息模板测试"""

    def test_render_success_template(self):
        text = MessageTemplates.render('APP_EXECUTION_SUCCESS', {
            'task_name': 'T1',
            'task_type': '套件执行',
            'run_time': '2026-01-01 00:00:00',
            'device': 'device1',
            'extra': ''
        })
        self.assertIn('APP 自动化定时任务执行成功', text)
        self.assertIn('T1', text)

    def test_render_unknown_template_raises(self):
        with self.assertRaises(ValueError):
            MessageTemplates.render('NOT_EXIST', {})
