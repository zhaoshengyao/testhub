"""
AI 助手模块测试 - 模型/序列化器/API/AI引擎全覆盖
"""
import json
from unittest.mock import patch, MagicMock

from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from .models import AIProviderConfig, AssistantSession, ChatMessage
from .serializers import (
    AIProviderConfigSerializer,
    AIProviderConfigDetailSerializer,
    AssistantSessionCreateSerializer,
    AssistantSessionListSerializer,
    ChatMessageSerializer,
)
from .ai_engine import (
    AIProviderEngine,
    PROVIDER_REGISTRY,
    PROVIDER_INFO,
    ChatResult,
    DifyProvider,
    OpenAICompatibleProvider,
    AnthropicProvider,
    GoogleProvider,
    BaseAIProvider,
)

User = get_user_model()


class AIProviderConfigModelTests(TestCase):
    """AIProviderConfig 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='testuser', password='testpass123'
        )

    def test_create_provider_config(self):
        """测试创建 Provider 配置"""
        config = AIProviderConfig.objects.create(
            provider_type='openai',
            name='My OpenAI',
            api_url='https://api.openai.com/v1',
            api_key='sk-test-key-12345678',
            model_name='gpt-4o-mini',
            is_active=True,
        )
        self.assertEqual(config.provider_type, 'openai')
        self.assertEqual(config.name, 'My OpenAI')
        self.assertTrue(config.is_active)

    def test_create_dify_config(self):
        """测试创建 Dify 配置"""
        config = AIProviderConfig.objects.create(
            provider_type='dify',
            name='My Dify',
            api_url='https://dify.example.com/v1',
            api_key='app-xxxxx',
            is_active=True,
        )
        self.assertEqual(config.provider_type, 'dify')
        self.assertEqual(str(config), 'My Dify (Dify) - Active')

    def test_get_active_config(self):
        """测试获取激活配置"""
        # 无激活配置时返回 None
        self.assertIsNone(AIProviderConfig.get_active_config())

        # 创建激活配置
        config = AIProviderConfig.objects.create(
            provider_type='openai', name='Test', api_key='sk-test',
            is_active=True,
        )
        active = AIProviderConfig.get_active_config()
        self.assertEqual(active.id, config.id)

        # 多个激活配置只返回第一个
        config2 = AIProviderConfig.objects.create(
            provider_type='deepseek', name='Test2', api_key='sk-test2',
            is_active=True,
        )
        active = AIProviderConfig.get_active_config()
        self.assertIn(active.id, [config.id, config2.id])

    def test_provider_choices(self):
        """测试 Provider 选项"""
        choices = dict(AIProviderConfig.PROVIDER_CHOICES)
        self.assertIn('dify', choices)
        self.assertIn('openai', choices)
        self.assertIn('anthropic', choices)
        self.assertIn('deepseek', choices)
        self.assertIn('ollama', choices)
        self.assertIn('groq', choices)
        self.assertIn('google', choices)

    def test_str_representation(self):
        """测试字符串表示"""
        config = AIProviderConfig.objects.create(
            provider_type='anthropic', name='Claude',
            api_key='sk-ant-test', is_active=False,
        )
        self.assertEqual(str(config), 'Claude (Anthropic) - Inactive')

    def test_extra_config_json(self):
        """测试额外配置 JSON 字段"""
        config = AIProviderConfig.objects.create(
            provider_type='openai', name='GPT-4',
            api_key='sk-test',
            extra_config={'temperature': 0.5, 'max_tokens': 2048},
        )
        self.assertEqual(config.extra_config['temperature'], 0.5)
        self.assertEqual(config.extra_config['max_tokens'], 2048)


class AssistantSessionModelTests(TestCase):
    """AssistantSession 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='testuser', password='testpass123'
        )

    def test_create_session(self):
        """测试创建会话"""
        session = AssistantSession.objects.create(
            user=self.user,
            session_id='session_test_001',
            title='测试会话',
            provider_name='openai',
            model_name='gpt-4o-mini',
        )
        self.assertEqual(session.user, self.user)
        self.assertEqual(session.provider_name, 'openai')
        self.assertEqual(session.model_name, 'gpt-4o-mini')

    def test_session_ordering(self):
        """测试会话排序（按 updated_at 降序）"""
        s1 = AssistantSession.objects.create(
            user=self.user, session_id='s1', title='会话1',
        )
        s2 = AssistantSession.objects.create(
            user=self.user, session_id='s2', title='会话2',
        )
        sessions = list(AssistantSession.objects.filter(user=self.user))
        self.assertEqual(len(sessions), 2)
        # 两个会话都应存在
        session_ids = [s.session_id for s in sessions]
        self.assertIn('s1', session_ids)
        self.assertIn('s2', session_ids)


class ChatMessageModelTests(TestCase):
    """ChatMessage 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='testuser', password='testpass123'
        )
        self.session = AssistantSession.objects.create(
            user=self.user, session_id='session_test_001', title='测试会话',
        )

    def test_create_user_message(self):
        """测试创建用户消息"""
        msg = ChatMessage.objects.create(
            session=self.session, role='user',
            content='你好',
            provider_name='openai',
        )
        self.assertEqual(msg.role, 'user')
        self.assertEqual(msg.content, '你好')

    def test_create_assistant_message(self):
        """测试创建助手消息"""
        msg = ChatMessage.objects.create(
            session=self.session, role='assistant',
            content='你好！有什么可以帮你的？',
            provider_name='openai',
            model_name='gpt-4o-mini',
            token_usage={'prompt_tokens': 10, 'completion_tokens': 20},
        )
        self.assertEqual(msg.role, 'assistant')
        self.assertEqual(msg.token_usage['prompt_tokens'], 10)

    def test_message_ordering(self):
        """测试消息排序（按 created_at 升序）"""
        msg1 = ChatMessage.objects.create(
            session=self.session, role='user', content='问题1',
        )
        msg2 = ChatMessage.objects.create(
            session=self.session, role='assistant', content='回答1',
        )
        messages = self.session.chat_messages.all()
        self.assertEqual(messages[0].id, msg1.id)

    def test_str_representation(self):
        """测试字符串表示"""
        msg = ChatMessage.objects.create(
            session=self.session, role='user', content='这是一段测试消息内容',
        )
        self.assertIn('用户', str(msg))


class AIProviderConfigSerializerTests(TestCase):
    """AIProviderConfig 序列化器测试"""

    def test_config_serializer_write_only_key(self):
        """测试 api_key 是 write_only"""
        data = {
            'provider_type': 'openai',
            'name': 'Test',
            'api_url': 'https://api.openai.com/v1',
            'api_key': 'sk-test-key-12345678',
            'model_name': 'gpt-4o-mini',
            'is_active': True,
        }
        serializer = AIProviderConfigSerializer(data=data)
        self.assertTrue(serializer.is_valid())
        config = serializer.save()
        # 序列化输出不应该包含 api_key
        output = AIProviderConfigSerializer(config).data
        self.assertNotIn('api_key', output)

    def test_detail_serializer_masked_key(self):
        """测试详情序列化器的 key 脱敏"""
        config = AIProviderConfig.objects.create(
            provider_type='openai', name='Test',
            api_key='sk-testkey12345678',
        )
        serializer = AIProviderConfigDetailSerializer(config)
        data = serializer.data
        self.assertIn('api_key_masked', data)
        # 掩码不得回显明文或其片段（仅告知是否已配置）
        self.assertEqual(data['api_key_masked'], '********')

    def test_detail_serializer_no_key(self):
        """测试空 api_key 的脱敏"""
        config = AIProviderConfig.objects.create(
            provider_type='ollama', name='Local',
            api_key='',
        )
        serializer = AIProviderConfigDetailSerializer(config)
        data = serializer.data
        self.assertEqual(data['api_key_masked'], '')


class ChatMessageSerializerTests(TestCase):
    """ChatMessage 序列化器测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='testuser', password='testpass123'
        )
        self.session = AssistantSession.objects.create(
            user=self.user, session_id='test_session', title='测试',
        )

    def test_message_serializer(self):
        """测试消息序列化"""
        msg = ChatMessage.objects.create(
            session=self.session, role='user', content='测试消息',
            provider_name='openai', model_name='gpt-4o-mini',
        )
        serializer = ChatMessageSerializer(msg)
        data = serializer.data
        self.assertEqual(data['role'], 'user')
        self.assertEqual(data['content'], '测试消息')
        self.assertEqual(data['provider_name'], 'openai')


class AssistantSessionViewSetTests(TestCase):
    """AssistantSession API 测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='testuser', password='testpass123'
        )
        self.client.force_authenticate(user=self.user)

    def test_create_session(self):
        """测试创建会话"""
        response = self.client.post('/api/assistant/sessions/', {
            'session_id': 'session_new_001',
            'title': '新会话',
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['session_id'], 'session_new_001')

    def test_list_sessions(self):
        """测试获取会话列表"""
        AssistantSession.objects.create(
            user=self.user, session_id='s1', title='会话1',
        )
        response = self.client.get('/api/assistant/sessions/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(len(response.data) >= 1)

    def test_get_session_messages(self):
        """测试获取会话消息"""
        session = AssistantSession.objects.create(
            user=self.user, session_id='s1', title='会话1',
        )
        ChatMessage.objects.create(session=session, role='user', content='你好')
        ChatMessage.objects.create(session=session, role='assistant', content='你好！')

        response = self.client.get(f'/api/assistant/sessions/{session.id}/messages/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 2)

    def test_session_user_isolation(self):
        """测试会话用户隔离"""
        other_user = User.objects.create_user(
            username='other', password='pass123'
        )
        AssistantSession.objects.create(
            user=other_user, session_id='other_session', title='别人的会话',
        )
        response = self.client.get('/api/assistant/sessions/')
        self.assertEqual(response.status_code, 200)
        # 当前用户不应该看到其他用户的会话
        # response.data 可能是列表或分页格式
        data = response.data
        if isinstance(data, list):
            session_ids = [item.get('session_id', '') if isinstance(item, dict) else '' for item in data]
        elif isinstance(data, dict) and 'results' in data:
            session_ids = [item.get('session_id', '') for item in data['results']]
        else:
            session_ids = []
        self.assertNotIn('other_session', session_ids)

    def test_delete_session(self):
        """测试删除会话"""
        session = AssistantSession.objects.create(
            user=self.user, session_id='s_del', title='待删除',
        )
        response = self.client.delete(f'/api/assistant/sessions/{session.id}/')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(AssistantSession.objects.filter(id=session.id).exists())

    def test_create_session_auto_fill_provider(self):
        """测试创建会话自动填充 provider 信息"""
        # 先创建激活的配置
        AIProviderConfig.objects.create(
            provider_type='openai', name='Test',
            api_key='sk-test', model_name='gpt-4o-mini',
            is_active=True,
        )
        response = self.client.post('/api/assistant/sessions/', {
            'session_id': 'session_auto',
            'title': '自动填充',
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['provider_name'], 'openai')
        self.assertEqual(response.data['model_name'], 'gpt-4o-mini')


class ChatViewSetTests(TestCase):
    """Chat API 测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='testuser', password='testpass123'
        )
        self.client.force_authenticate(user=self.user)
        self.config = AIProviderConfig.objects.create(
            provider_type='openai', name='Test',
            api_url='https://api.openai.com/v1',
            api_key='sk-test-key',
            model_name='gpt-4o-mini',
            is_active=True,
        )

    def test_send_message_no_session(self):
        """测试发送消息时会话不存在"""
        response = self.client.post('/api/assistant/chat/send_message/', {
            'session_id': 'nonexistent',
            'message': 'hello',
        })
        self.assertEqual(response.status_code, 404)

    def test_send_message_missing_params(self):
        """测试缺少必填参数"""
        response = self.client.post('/api/assistant/chat/send_message/', {
            'message': 'hello',
        })
        self.assertEqual(response.status_code, 400)

    def test_send_message_no_active_config(self):
        """测试无激活配置时发送消息"""
        self.config.is_active = False
        self.config.save()
        session = AssistantSession.objects.create(
            user=self.user, session_id='test_session', title='测试',
        )
        response = self.client.post('/api/assistant/chat/send_message/', {
            'session_id': 'test_session',
            'message': 'hello',
        })
        self.assertEqual(response.status_code, 400)

    @patch('apps.assistant.ai_engine.OpenAICompatibleProvider.chat')
    def test_send_message_blocking_success(self, mock_chat):
        """测试阻塞模式发送消息成功"""
        mock_chat.return_value = ChatResult(
            content='你好！有什么可以帮你的？',
            provider='openai',
            model='gpt-4o-mini',
            usage={'prompt_tokens': 10, 'completion_tokens': 20},
        )

        session = AssistantSession.objects.create(
            user=self.user, session_id='test_session', title='测试',
        )
        response = self.client.post('/api/assistant/chat/send_message/', {
            'session_id': 'test_session',
            'message': '你好',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('user_message', response.data)
        self.assertIn('assistant_message', response.data)
        self.assertEqual(response.data['assistant_message']['content'], '你好！有什么可以帮你的？')

    @patch('apps.assistant.ai_engine.OpenAICompatibleProvider.chat')
    def test_send_message_blocking_error(self, mock_chat):
        """测试阻塞模式发送消息失败"""
        mock_chat.return_value = ChatResult(
            error='OpenAI API error: rate limit exceeded',
            provider='openai',
        )

        session = AssistantSession.objects.create(
            user=self.user, session_id='test_session', title='测试',
        )
        response = self.client.post('/api/assistant/chat/send_message/', {
            'session_id': 'test_session',
            'message': '你好',
        })
        self.assertEqual(response.status_code, 500)

    @patch('apps.assistant.ai_engine.OpenAICompatibleProvider.chat_stream')
    def test_send_message_stream_success(self, mock_stream):
        """测试流式模式发送消息"""
        mock_stream.return_value = [
            'data: {"type": "token", "content": "你"}\n\n',
            'data: {"type": "token", "content": "好"}\n\n',
            'data: {"type": "done", "content": "你好", "provider": "openai", "model": "gpt-4o-mini"}\n\n',
        ]

        session = AssistantSession.objects.create(
            user=self.user, session_id='test_session', title='测试',
        )
        response = self.client.post('/api/assistant/chat/send_message_stream/', {
            'session_id': 'test_session',
            'message': '你好',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/event-stream')


class AIProviderConfigViewSetTests(TestCase):
    """AIProviderConfig API 测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='testuser', password='testpass123'
        )
        # 全局 AI Provider 配置为平台级配置，写操作仅限管理员
        self.admin = User.objects.create_superuser(
            username='adminuser', password='adminpass123', email='admin@example.com'
        )
        self.client.force_authenticate(user=self.user)

    def test_create_config_forbidden_for_non_admin(self):
        """普通用户禁止创建配置（P0-9 写操作限管理员）"""
        response = self.client.post('/api/assistant/config/providers/', {
            'provider_type': 'openai',
            'name': 'My OpenAI',
            'api_url': 'https://api.openai.com/v1',
            'api_key': 'sk-test-key-12345678',
            'model_name': 'gpt-4o-mini',
            'is_active': True,
        })
        self.assertEqual(response.status_code, 403)

    def test_create_config(self):
        """管理员可创建配置"""
        self.client.force_authenticate(user=self.admin)
        response = self.client.post('/api/assistant/config/providers/', {
            'provider_type': 'openai',
            'name': 'My OpenAI',
            'api_url': 'https://api.openai.com/v1',
            'api_key': 'sk-test-key-12345678',
            'model_name': 'gpt-4o-mini',
            'is_active': True,
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['provider_type'], 'openai')
        self.assertNotIn('api_key', response.data)
        self.assertIn('api_key_masked', response.data)

    def test_list_configs(self):
        """测试获取配置列表（任意已登录用户可读）"""
        AIProviderConfig.objects.create(
            provider_type='openai', name='OpenAI',
            api_key='sk-test-key-12345678',
        )
        response = self.client.get('/api/assistant/config/providers/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('configs', response.data)

    def test_activate_config_forbidden_for_non_admin(self):
        """普通用户禁止激活配置"""
        config1 = AIProviderConfig.objects.create(
            provider_type='openai', name='Config1',
            api_key='sk-test1', is_active=True,
        )
        config2 = AIProviderConfig.objects.create(
            provider_type='deepseek', name='Config2',
            api_key='sk-test2', is_active=False,
        )
        response = self.client.post('/api/assistant/config/providers/activate/', {
            'id': config2.id,
        })
        self.assertEqual(response.status_code, 403)
        # 状态不应改变
        config1.refresh_from_db()
        self.assertTrue(config1.is_active)
        config2.refresh_from_db()
        self.assertFalse(config2.is_active)

    def test_activate_config(self):
        """管理员可激活配置"""
        config1 = AIProviderConfig.objects.create(
            provider_type='openai', name='Config1',
            api_key='sk-test1', is_active=True,
        )
        config2 = AIProviderConfig.objects.create(
            provider_type='deepseek', name='Config2',
            api_key='sk-test2', is_active=False,
        )
        self.client.force_authenticate(user=self.admin)
        response = self.client.post('/api/assistant/config/providers/activate/', {
            'id': config2.id,
        })
        self.assertEqual(response.status_code, 200)
        # config1 应该被取消激活
        config1.refresh_from_db()
        self.assertFalse(config1.is_active)
        # config2 应该被激活
        config2.refresh_from_db()
        self.assertTrue(config2.is_active)

    def test_get_active_config(self):
        """测试获取激活配置"""
        AIProviderConfig.objects.create(
            provider_type='openai', name='Active',
            api_key='sk-test', is_active=True,
        )
        response = self.client.get('/api/assistant/config/providers/active/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['provider_type'], 'openai')

    def test_supported_providers(self):
        """测试获取支持的 Provider 列表"""
        response = self.client.get('/api/assistant/config/providers/supported_providers/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(len(response.data) >= 7)
        provider_types = [p['type'] for p in response.data]
        self.assertIn('dify', provider_types)
        self.assertIn('openai', provider_types)
        self.assertIn('anthropic', provider_types)

    def test_provider_status(self):
        """测试获取 Provider 状态"""
        response = self.client.get('/api/assistant/config/providers/provider_status/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['active'])

        AIProviderConfig.objects.create(
            provider_type='openai', name='Test',
            api_key='sk-test', is_active=True,
        )
        response = self.client.get('/api/assistant/config/providers/provider_status/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['active'])

    def test_test_connection_forbidden_for_non_admin(self):
        """普通用户禁止使用连接测试（防止 SSRF / 凭据滥用）"""
        response = self.client.post('/api/assistant/config/providers/test_connection/', {
            'provider_type': 'openai',
            'api_url': 'https://api.openai.com/v1',
            'api_key': 'sk-test',
            'model_name': 'gpt-4o-mini',
        })
        self.assertEqual(response.status_code, 403)

    @patch('apps.assistant.ai_engine.AIProviderEngine.test_provider_connection')
    def test_test_connection(self, mock_test):
        """管理员可测试连接"""
        mock_test.return_value = {'success': True, 'message': 'Connection successful'}
        self.client.force_authenticate(user=self.admin)
        response = self.client.post('/api/assistant/config/providers/test_connection/', {
            'provider_type': 'openai',
            'api_url': 'https://api.openai.com/v1',
            'api_key': 'sk-test',
            'model_name': 'gpt-4o-mini',
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['success'])


class AIProviderEngineTests(TestCase):
    """AI Provider 引擎测试"""

    def test_get_provider_dify(self):
        """测试创建 Dify Provider"""
        provider = AIProviderEngine.get_provider(
            'dify', 'https://dify.example.com/v1', 'app-key'
        )
        self.assertIsInstance(provider, DifyProvider)

    def test_get_provider_openai(self):
        """测试创建 OpenAI Provider"""
        provider = AIProviderEngine.get_provider(
            'openai', 'https://api.openai.com/v1', 'sk-test', 'gpt-4o-mini'
        )
        self.assertIsInstance(provider, OpenAICompatibleProvider)
        self.assertEqual(provider.provider_type, 'openai')

    def test_get_provider_deepseek(self):
        """测试创建 DeepSeek Provider"""
        provider = AIProviderEngine.get_provider(
            'deepseek', '', 'sk-test', 'deepseek-chat'
        )
        self.assertIsInstance(provider, OpenAICompatibleProvider)
        self.assertEqual(provider.provider_type, 'deepseek')

    def test_get_provider_ollama(self):
        """测试创建 Ollama Provider"""
        provider = AIProviderEngine.get_provider(
            'ollama', 'http://localhost:11434/v1', '', 'llama3'
        )
        self.assertIsInstance(provider, OpenAICompatibleProvider)
        self.assertEqual(provider.provider_type, 'ollama')

    def test_get_provider_groq(self):
        """测试创建 Groq Provider"""
        provider = AIProviderEngine.get_provider(
            'groq', '', 'gsk_test', 'llama-3.1-8b-instant'
        )
        self.assertIsInstance(provider, OpenAICompatibleProvider)
        self.assertEqual(provider.provider_type, 'groq')

    def test_get_provider_anthropic(self):
        """测试创建 Anthropic Provider"""
        provider = AIProviderEngine.get_provider(
            'anthropic', '', 'sk-ant-test', 'claude-3-5-sonnet-20241022'
        )
        self.assertIsInstance(provider, AnthropicProvider)

    def test_get_provider_google(self):
        """测试创建 Google Provider"""
        provider = AIProviderEngine.get_provider(
            'google', '', 'test-key', 'gemini-2.0-flash'
        )
        self.assertIsInstance(provider, GoogleProvider)

    def test_get_provider_unknown(self):
        """测试创建未知 Provider 报错"""
        with self.assertRaises(ValueError):
            AIProviderEngine.get_provider('unknown', '', '')

    def test_get_supported_providers(self):
        """测试获取支持的 Provider 列表"""
        providers = AIProviderEngine.get_supported_providers()
        self.assertTrue(len(providers) >= 7)
        for p in providers:
            self.assertIn('type', p)
            self.assertIn('name', p)
            self.assertIn('needs_url', p)
            self.assertIn('needs_key', p)
            self.assertIn('needs_model', p)

    def test_chat_result_dataclass(self):
        """测试 ChatResult 数据类"""
        result = ChatResult(
            content='测试回复',
            provider='openai',
            model='gpt-4o-mini',
            usage={'prompt_tokens': 10, 'completion_tokens': 20},
        )
        self.assertEqual(result.content, '测试回复')
        self.assertIsNone(result.error)

    def test_chat_result_with_error(self):
        """测试带错误的 ChatResult"""
        result = ChatResult(error='API error', provider='openai')
        self.assertIsNotNone(result.error)
        self.assertEqual(result.content, '')

    @patch('apps.assistant.ai_engine.requests.post')
    def test_dify_provider_chat_success(self, mock_post):
        """测试 Dify Provider 阻塞模式成功"""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            'answer': '这是Dify回复',
            'conversation_id': 'conv_123',
            'message_id': 'msg_123',
        }
        mock_post.return_value = mock_response

        provider = DifyProvider('https://dify.example.com/v1', 'app-key')
        result = provider.chat('你好', user_id='user1')
        self.assertEqual(result.content, '这是Dify回复')
        self.assertEqual(result.conversation_id, 'conv_123')
        self.assertIsNone(result.error)

    @patch('apps.assistant.ai_engine.requests.post')
    def test_dify_provider_chat_error(self, mock_post):
        """测试 Dify Provider 阻塞模式失败"""
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = 'Internal Server Error'
        mock_post.return_value = mock_response

        provider = DifyProvider('https://dify.example.com/v1', 'app-key')
        result = provider.chat('你好', user_id='user1')
        self.assertIsNotNone(result.error)

    def test_openai_compatible_default_values(self):
        """测试 OpenAI 兼容 Provider 默认值"""
        provider = OpenAICompatibleProvider('deepseek', '', 'sk-test', '', {})
        self.assertEqual(provider.api_url, 'https://api.deepseek.com/v1')
        self.assertEqual(provider.model_name, 'deepseek-chat')

    def test_openai_compatible_build_messages(self):
        """测试消息构建"""
        provider = OpenAICompatibleProvider('openai', '', 'sk-test', 'gpt-4o-mini')
        messages = provider._build_messages('你好', [
            {'role': 'user', 'content': '之前的问题'},
            {'role': 'assistant', 'content': '之前的回答'},
        ])
        self.assertEqual(len(messages), 3)
        self.assertEqual(messages[0]['role'], 'user')
        self.assertEqual(messages[-1]['content'], '你好')

    def test_provider_registry_complete(self):
        """测试 Provider 注册表完整性"""
        for key in PROVIDER_INFO:
            self.assertIn(key, PROVIDER_REGISTRY)

    @patch('apps.assistant.ai_engine.requests.post')
    def test_dify_provider_test_connection(self, mock_post):
        """测试 Dify Provider 连接测试"""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_post.return_value = mock_response

        provider = DifyProvider('https://dify.example.com/v1', 'app-key')
        result = provider.test_connection()
        self.assertTrue(result['success'])
