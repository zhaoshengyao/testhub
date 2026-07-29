"""
多 Provider AI 引擎 - 支持 OpenAI/Anthropic/Dify/DeepSeek/Ollama/Groq/Google GenAI
利用项目已安装的 SDK 实现统一的聊天接口，支持阻塞和流式（SSE）两种响应模式。
"""

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Generator, Optional

import requests

from apps.core.security import validate_ssrf_url

logger = logging.getLogger(__name__)


@dataclass
class ChatResult:
    """聊天结果数据类"""
    content: str = ''
    conversation_id: Optional[str] = None
    message_id: Optional[str] = None
    provider: str = ''
    model: str = ''
    error: Optional[str] = None
    usage: dict = field(default_factory=dict)


class BaseAIProvider:
    """AI Provider 基类"""

    def __init__(self, api_url: str, api_key: str, model_name: str = '', extra_config: dict = None):
        # SSRF 防护：api_url 可能是用户配置的外部/内网 LLM 地址。
        # 始终屏蔽云元数据（169.254.169.254 等）；保留 allow_private 以兼容
        # 自托管 LLM（如本机 Ollama http://localhost:11434）。
        if api_url:
            validate_ssrf_url(api_url, allow_private=True)
        self.api_url = (api_url or '').rstrip('/')
        self.api_key = api_key
        self.model_name = model_name
        self.extra_config = extra_config or {}

    def chat(self, message: str, conversation_id: str = None, user_id: str = '',
             history: list = None, stream: bool = False) -> ChatResult:
        """阻塞模式聊天"""
        raise NotImplementedError

    def chat_stream(self, message: str, conversation_id: str = None, user_id: str = '',
                    history: list = None) -> Generator:
        """流式模式聊天 - 生成 SSE 格式事件"""
        raise NotImplementedError

    def test_connection(self) -> dict:
        """测试连接"""
        raise NotImplementedError


class DifyProvider(BaseAIProvider):
    """Dify API Provider - 使用 requests 直接调用 Dify REST API"""

    def chat(self, message, conversation_id=None, user_id='', history=None, stream=False):
        headers = {
            'Authorization': f'Bearer {self.api_key}',
            'Content-Type': 'application/json'
        }
        payload = {
            'inputs': {},
            'query': message,
            'user': user_id,
            'response_mode': 'blocking'
        }
        if conversation_id:
            payload['conversation_id'] = conversation_id

        try:
            response = requests.post(
                f'{self.api_url}/chat-messages',
                headers=headers,
                json=payload,
                timeout=60
            )
            if response.status_code == 200:
                data = response.json()
                return ChatResult(
                    content=data.get('answer', ''),
                    conversation_id=data.get('conversation_id'),
                    message_id=data.get('message_id'),
                    provider='dify',
                    model='dify',
                    usage=data.get('metadata', {}).get('usage', {})
                )
            else:
                return ChatResult(
                    error=f'Dify API error: {response.status_code}',
                    provider='dify'
                )
        except requests.exceptions.Timeout:
            return ChatResult(error='Dify API request timeout', provider='dify')
        except requests.exceptions.RequestException as e:
            return ChatResult(error=f'Dify API request failed: {str(e)}', provider='dify')

    def chat_stream(self, message, conversation_id=None, user_id='', history=None):
        headers = {
            'Authorization': f'Bearer {self.api_key}',
            'Content-Type': 'application/json'
        }
        payload = {
            'inputs': {},
            'query': message,
            'user': user_id,
            'response_mode': 'streaming'
        }
        if conversation_id:
            payload['conversation_id'] = conversation_id

        try:
            response = requests.post(
                f'{self.api_url}/chat-messages',
                headers=headers,
                json=payload,
                stream=True,
                timeout=120
            )
            if response.status_code != 200:
                yield f'data: {json.dumps({"type": "error", "content": f"Dify API error: {response.status_code}"})}\n\n'
                return

            full_content = ''
            conv_id = None
            msg_id = None
            for line in response.iter_lines(decode_unicode=True):
                if not line:
                    continue
                if line.startswith('data: '):
                    try:
                        event_data = json.loads(line[6:])
                        event_type = event_data.get('event')

                        if event_type == 'message':
                            # 每个消息事件包含完整 answer（Dify streaming 特性）
                            answer = event_data.get('answer', '')
                            # 计算增量 token
                            new_content = answer[len(full_content):]
                            full_content = answer
                            if new_content:
                                yield f'data: {json.dumps({"type": "token", "content": new_content})}\n\n'

                        elif event_type == 'message_end':
                            conv_id = event_data.get('conversation_id')
                            msg_id = event_data.get('message_id')
                            metadata = event_data.get('metadata', {})
                            usage = metadata.get('usage', {})
                            yield f'data: {json.dumps({"type": "done", "conversation_id": conv_id, "message_id": msg_id, "content": full_content, "provider": "dify", "usage": usage})}\n\n'

                        elif event_type == 'error':
                            yield f'data: {json.dumps({"type": "error", "content": event_data.get("message", "Unknown error")})}\n\n'

                    except json.JSONDecodeError:
                        continue

        except requests.exceptions.Timeout:
            yield f'data: {json.dumps({"type": "error", "content": "Dify API stream timeout"})}\n\n'
        except requests.exceptions.RequestException as e:
            yield f'data: {json.dumps({"type": "error", "content": f"Dify API stream failed: {str(e)}"})}\n\n'

    def test_connection(self):
        try:
            headers = {
                'Authorization': f'Bearer {self.api_key}',
                'Content-Type': 'application/json'
            }
            payload = {'inputs': {}, 'query': 'test', 'user': 'test_user'}
            response = requests.post(
                f'{self.api_url}/chat-messages',
                headers=headers,
                json=payload,
                timeout=30
            )
            if response.status_code == 200:
                return {'success': True, 'message': 'Dify connection successful'}
            return {'success': False, 'error': f'Connection failed: {response.status_code}'}
        except requests.exceptions.Timeout:
            return {'success': False, 'error': 'Connection timeout'}
        except requests.exceptions.RequestException as e:
            return {'success': False, 'error': f'Connection error: {str(e)}'}


class OpenAICompatibleProvider(BaseAIProvider):
    """OpenAI 兼容 API Provider - 支持 OpenAI/DeepSeek/Ollama/Groq 等"""

    PROVIDER_SDK_MAP = {
        'openai': 'openai',
        'deepseek': 'openai',   # DeepSeek uses OpenAI-compatible API
        'ollama': 'ollama',     # Ollama has its own SDK but also supports OpenAI-compatible
        'groq': 'groq',         # Groq has its own SDK
    }

    # 各 provider 的默认 API base URL
    DEFAULT_API_BASES = {
        'openai': 'https://api.openai.com/v1',
        'deepseek': 'https://api.deepseek.com/v1',
        'ollama': 'http://localhost:11434/v1',
        'groq': 'https://api.groq.com/openai/v1',
    }

    # 各 provider 的默认模型
    DEFAULT_MODELS = {
        'openai': 'gpt-4o-mini',
        'deepseek': 'deepseek-chat',
        'ollama': 'llama3',
        'groq': 'llama-3.1-8b-instant',
    }

    def __init__(self, provider_type, api_url, api_key, model_name='', extra_config=None):
        super().__init__(api_url, api_key, model_name, extra_config)
        self.provider_type = provider_type
        if not self.api_url:
            self.api_url = self.DEFAULT_API_BASES.get(provider_type, '')
        if not self.model_name:
            self.model_name = self.DEFAULT_MODELS.get(provider_type, '')

    def _get_client(self):
        """获取对应 SDK 的 client"""
        sdk = self.PROVIDER_SDK_MAP.get(self.provider_type, 'openai')

        if sdk == 'openai':
            from openai import OpenAI
            return OpenAI(
                base_url=self.api_url,
                api_key=self.api_key or 'not-needed'  # Ollama 不需要 key
            )
        elif sdk == 'groq':
            from groq import Groq
            return Groq(api_key=self.api_key)
        elif sdk == 'ollama':
            from ollama import Client
            return Client(host=self.api_url.replace('/v1', ''))

    def chat(self, message, conversation_id=None, user_id='', history=None, stream=False):
        messages = self._build_messages(message, history)

        try:
            if self.provider_type == 'ollama':
                # Ollama SDK 使用不同 API
                from ollama import Client
                client = Client(host=self.api_url.replace('/v1', ''))
                response = client.chat(
                    model=self.model_name,
                    messages=messages,
                )
                return ChatResult(
                    content=response.get('message', {}).get('content', ''),
                    provider=self.provider_type,
                    model=self.model_name,
                    usage=response.get('usage', {}) if isinstance(response, dict) else {}
                )
            else:
                client = self._get_client()
                temperature = self.extra_config.get('temperature', 0.7)
                max_tokens = self.extra_config.get('max_tokens', 4096)

                response = client.chat.completions.create(
                    model=self.model_name,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    stream=False,
                    user=user_id if user_id else None,
                )
                choice = response.choices[0]
                result = ChatResult(
                    content=choice.message.content or '',
                    provider=self.provider_type,
                    model=self.model_name,
                )
                if hasattr(response, 'usage') and response.usage:
                    result.usage = {
                        'prompt_tokens': response.usage.prompt_tokens,
                        'completion_tokens': response.usage.completion_tokens,
                        'total_tokens': response.usage.total_tokens,
                    }
                return result

        except Exception as e:
            logger.error(f'{self.provider_type} chat error: {str(e)}')
            return ChatResult(error=f'{self.provider_type} error: {str(e)}', provider=self.provider_type)

    def chat_stream(self, message, conversation_id=None, user_id='', history=None):
        messages = self._build_messages(message, history)

        try:
            if self.provider_type == 'ollama':
                # Ollama streaming
                from ollama import Client
                client = Client(host=self.api_url.replace('/v1', ''))
                stream = client.chat(
                    model=self.model_name,
                    messages=messages,
                    stream=True,
                )
                full_content = ''
                for chunk in stream:
                    content = chunk.get('message', {}).get('content', '')
                    if content:
                        new_content = content[len(full_content):]
                        full_content = content
                        if new_content:
                            yield f'data: {json.dumps({"type": "token", "content": new_content})}\n\n'
                    if chunk.get('done', False):
                        yield f'data: {json.dumps({"type": "done", "content": full_content, "provider": self.provider_type, "model": self.model_name})}\n\n'
                return

            else:
                # OpenAI-compatible streaming (works for OpenAI, DeepSeek, Groq)
                client = self._get_client()
                temperature = self.extra_config.get('temperature', 0.7)
                max_tokens = self.extra_config.get('max_tokens', 4096)

                stream = client.chat.completions.create(
                    model=self.model_name,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    stream=True,
                    user=user_id if user_id else None,
                )

                full_content = ''
                for chunk in stream:
                    if chunk.choices and chunk.choices[0].delta:
                        delta = chunk.choices[0].delta
                        if delta.content:
                            full_content += delta.content
                            yield f'data: {json.dumps({"type": "token", "content": delta.content})}\n\n'

                    if chunk.choices and chunk.choices[0].finish_reason == 'stop':
                        yield f'data: {json.dumps({"type": "done", "content": full_content, "provider": self.provider_type, "model": self.model_name})}\n\n'
                        return

                # 如果流结束但没有 stop 信号
                if full_content:
                    yield f'data: {json.dumps({"type": "done", "content": full_content, "provider": self.provider_type, "model": self.model_name})}\n\n'

        except Exception as e:
            logger.error(f'{self.provider_type} stream error: {str(e)}')
            yield f'data: {json.dumps({"type": "error", "content": f"{self.provider_type} stream error: {str(e)}"})}\n\n'

    def test_connection(self):
        try:
            result = self.chat('test', user_id='test_user')
            if result.error:
                return {'success': False, 'error': result.error}
            return {'success': True, 'message': f'{self.provider_type} connection successful'}
        except Exception as e:
            return {'success': False, 'error': f'Connection error: {str(e)}'}

    def _build_messages(self, message, history=None):
        """构建 OpenAI 格式的 messages 列表"""
        messages = []
        if history:
            for h in history:
                role = h.get('role', 'user')
                content = h.get('content', '')
                if role in ('user', 'assistant') and content:
                    messages.append({'role': role, 'content': content})
        messages.append({'role': 'user', 'content': message})
        return messages


class AnthropicProvider(BaseAIProvider):
    """Anthropic Claude Provider"""

    DEFAULT_API_URL = 'https://api.anthropic.com'
    DEFAULT_MODEL = 'claude-3-5-sonnet-20241022'

    def __init__(self, api_url, api_key, model_name='', extra_config=None):
        super().__init__(api_url or self.DEFAULT_API_URL, api_key, model_name or self.DEFAULT_MODEL, extra_config)

    def _get_client(self):
        from anthropic import Anthropic
        return Anthropic(api_key=self.api_key)

    def chat(self, message, conversation_id=None, user_id='', history=None, stream=False):
        messages = self._build_messages(message, history)

        try:
            client = self._get_client()
            temperature = self.extra_config.get('temperature', 0.7)
            max_tokens = self.extra_config.get('max_tokens', 4096)

            response = client.messages.create(
                model=self.model_name,
                max_tokens=max_tokens,
                temperature=temperature,
                messages=messages,
            )

            content = ''
            if response.content:
                content = response.content[0].text

            return ChatResult(
                content=content,
                provider='anthropic',
                model=self.model_name,
                usage={
                    'prompt_tokens': response.usage.input_tokens if hasattr(response, 'usage') else 0,
                    'completion_tokens': response.usage.output_tokens if hasattr(response, 'usage') else 0,
                }
            )
        except Exception as e:
            logger.error(f'Anthropic chat error: {str(e)}')
            return ChatResult(error=f'Anthropic error: {str(e)}', provider='anthropic')

    def chat_stream(self, message, conversation_id=None, user_id='', history=None):
        messages = self._build_messages(message, history)

        try:
            client = self._get_client()
            temperature = self.extra_config.get('temperature', 0.7)
            max_tokens = self.extra_config.get('max_tokens', 4096)

            with client.messages.stream(
                model=self.model_name,
                max_tokens=max_tokens,
                temperature=temperature,
                messages=messages,
            ) as stream:
                full_content = ''
                for text in stream.text_stream:
                    full_content += text
                    yield f'data: {json.dumps({"type": "token", "content": text})}\n\n'

                yield f'data: {json.dumps({"type": "done", "content": full_content, "provider": "anthropic", "model": self.model_name})}\n\n'

        except Exception as e:
            logger.error(f'Anthropic stream error: {str(e)}')
            yield f'data: {json.dumps({"type": "error", "content": f"Anthropic stream error: {str(e)}"})}\n\n'

    def test_connection(self):
        try:
            result = self.chat('test', user_id='test_user')
            if result.error:
                return {'success': False, 'error': result.error}
            return {'success': True, 'message': 'Anthropic connection successful'}
        except Exception as e:
            return {'success': False, 'error': f'Connection error: {str(e)}'}

    def _build_messages(self, message, history=None):
        messages = []
        if history:
            for h in history:
                role = h.get('role', 'user')
                content = h.get('content', '')
                if role in ('user', 'assistant') and content:
                    messages.append({'role': role, 'content': content})
        messages.append({'role': 'user', 'content': message})
        return messages


class GoogleProvider(BaseAIProvider):
    """Google GenAI Provider"""

    DEFAULT_MODEL = 'gemini-2.0-flash'

    def __init__(self, api_url, api_key, model_name='', extra_config=None):
        # Google GenAI 不需要 api_url，使用 SDK 内置 endpoint
        super().__init__(api_url or '', api_key, model_name or self.DEFAULT_MODEL, extra_config)

    def _get_client(self):
        from google import genai
        return genai.Client(api_key=self.api_key)

    def chat(self, message, conversation_id=None, user_id='', history=None, stream=False):
        try:
            from google.genai import types

            client = self._get_client()
            temperature = self.extra_config.get('temperature', 0.7)
            max_tokens = self.extra_config.get('max_tokens', 4096)

            config = types.GenerateContentConfig(
                temperature=temperature,
                max_output_tokens=max_tokens,
            )

            # 构建对话历史
            contents = []
            if history:
                for h in history:
                    role = h.get('role', 'user')
                    content = h.get('content', '')
                    if role == 'user' and content:
                        contents.append(types.Content(
                            role='user',
                            parts=[types.Part.from_text(text=content)]
                        ))
                    elif role == 'assistant' and content:
                        contents.append(types.Content(
                            role='model',
                            parts=[types.Part.from_text(text=content)]
                        ))

            contents.append(types.Content(
                role='user',
                parts=[types.Part.from_text(text=message)]
            ))

            response = client.models.generate_content(
                model=self.model_name,
                contents=contents,
                config=config,
            )

            content = ''
            if response.candidates and response.candidates[0].content:
                content = response.candidates[0].content.parts[0].text

            return ChatResult(
                content=content,
                provider='google',
                model=self.model_name,
            )
        except Exception as e:
            logger.error(f'Google GenAI chat error: {str(e)}')
            return ChatResult(error=f'Google GenAI error: {str(e)}', provider='google')

    def chat_stream(self, message, conversation_id=None, user_id='', history=None):
        try:
            from google.genai import types

            client = self._get_client()
            temperature = self.extra_config.get('temperature', 0.7)
            max_tokens = self.extra_config.get('max_tokens', 4096)

            config = types.GenerateContentConfig(
                temperature=temperature,
                max_output_tokens=max_tokens,
            )

            contents = []
            if history:
                for h in history:
                    role = h.get('role', 'user')
                    content_text = h.get('content', '')
                    if role == 'user' and content_text:
                        contents.append(types.Content(
                            role='user',
                            parts=[types.Part.from_text(text=content_text)]
                        ))
                    elif role == 'assistant' and content_text:
                        contents.append(types.Content(
                            role='model',
                            parts=[types.Part.from_text(text=content_text)]
                        ))

            contents.append(types.Content(
                role='user',
                parts=[types.Part.from_text(text=message)]
            ))

            full_content = ''
            for chunk in client.models.generate_content_stream(
                model=self.model_name,
                contents=contents,
                config=config,
            ):
                if chunk.candidates and chunk.candidates[0].content:
                    for part in chunk.candidates[0].content.parts:
                        if part.text:
                            full_content += part.text
                            yield f'data: {json.dumps({"type": "token", "content": part.text})}\n\n'

            yield f'data: {json.dumps({"type": "done", "content": full_content, "provider": "google", "model": self.model_name})}\n\n'

        except Exception as e:
            logger.error(f'Google GenAI stream error: {str(e)}')
            yield f'data: {json.dumps({"type": "error", "content": f"Google GenAI stream error: {str(e)}"})}\n\n'

    def test_connection(self):
        try:
            result = self.chat('test', user_id='test_user')
            if result.error:
                return {'success': False, 'error': result.error}
            return {'success': True, 'message': 'Google GenAI connection successful'}
        except Exception as e:
            return {'success': False, 'error': f'Connection error: {str(e)}'}


# Provider 注册表
PROVIDER_REGISTRY = {
    'dify': DifyProvider,
    'openai': lambda url, key, model, config: OpenAICompatibleProvider('openai', url, key, model, config),
    'deepseek': lambda url, key, model, config: OpenAICompatibleProvider('deepseek', url, key, model, config),
    'ollama': lambda url, key, model, config: OpenAICompatibleProvider('ollama', url, key, model, config),
    'groq': lambda url, key, model, config: OpenAICompatibleProvider('groq', url, key, model, config),
    'anthropic': AnthropicProvider,
    'google': GoogleProvider,
}

# Provider 显示信息
PROVIDER_INFO = {
    'dify': {'name': 'Dify', 'icon': '🤖', 'needs_url': True, 'needs_key': True, 'needs_model': False},
    'openai': {'name': 'OpenAI', 'icon': '🌟', 'needs_url': False, 'needs_key': True, 'needs_model': True},
    'deepseek': {'name': 'DeepSeek', 'icon': '🔍', 'needs_url': False, 'needs_key': True, 'needs_model': True},
    'ollama': {'name': 'Ollama (本地)', 'icon': '🦙', 'needs_url': True, 'needs_key': False, 'needs_model': True},
    'groq': {'name': 'Groq', 'icon': '⚡', 'needs_url': False, 'needs_key': True, 'needs_model': True},
    'anthropic': {'name': 'Anthropic Claude', 'icon': '🎭', 'needs_url': False, 'needs_key': True, 'needs_model': True},
    'google': {'name': 'Google Gemini', 'icon': '✨', 'needs_url': False, 'needs_key': True, 'needs_model': True},
}


class AIProviderEngine:
    """AI Provider 引擎 - 统一调度多种 AI Provider"""

    @staticmethod
    def get_provider(provider_type: str, api_url: str, api_key: str,
                     model_name: str = '', extra_config: dict = None) -> BaseAIProvider:
        """根据类型创建 Provider 实例"""
        creator = PROVIDER_REGISTRY.get(provider_type)
        if not creator:
            raise ValueError(f'Unknown provider type: {provider_type}')

        if isinstance(creator, type):
            # 直接类（DifyProvider, AnthropicProvider, GoogleProvider）
            return creator(api_url, api_key, model_name, extra_config)
        else:
            # lambda 工厂函数（OpenAICompatibleProvider 子类型）
            return creator(api_url, api_key, model_name, extra_config)

    @staticmethod
    def get_provider_from_config(config) -> BaseAIProvider:
        """从 AIProviderConfig 模型实例创建 Provider"""
        return AIProviderEngine.get_provider(
            provider_type=config.provider_type,
            api_url=config.api_url,
            api_key=config.api_key,
            model_name=config.model_name,
            extra_config=config.extra_config or {}
        )

    @staticmethod
    def get_active_provider() -> Optional[BaseAIProvider]:
        """获取当前激活的 Provider"""
        from .models import AIProviderConfig
        config = AIProviderConfig.get_active_config()
        if not config:
            return None
        return AIProviderEngine.get_provider_from_config(config)

    @staticmethod
    def get_active_config_info() -> dict:
        """获取当前激活的配置信息"""
        from .models import AIProviderConfig
        config = AIProviderConfig.get_active_config()
        if not config:
            return {'active': False, 'provider': None}
        return {
            'active': True,
            'provider': config.provider_type,
            'model': config.model_name,
            'name': config.name,
            'provider_display': PROVIDER_INFO.get(config.provider_type, {}).get('name', config.provider_type),
        }

    @staticmethod
    def get_supported_providers() -> list:
        """获取支持的 Provider 列表"""
        result = []
        for key, info in PROVIDER_INFO.items():
            result.append({
                'type': key,
                'name': info['name'],
                'icon': info['icon'],
                'needs_url': info['needs_url'],
                'needs_key': info['needs_key'],
                'needs_model': info['needs_model'],
                'default_model': OpenAICompatibleProvider.DEFAULT_MODELS.get(key, '') if key != 'dify' else '',
            })
        return result

    @staticmethod
    def test_provider_connection(provider_type: str, api_url: str, api_key: str,
                                 model_name: str = '', extra_config: dict = None) -> dict:
        """测试指定 Provider 的连接"""
        try:
            provider = AIProviderEngine.get_provider(provider_type, api_url, api_key, model_name, extra_config)
            return provider.test_connection()
        except ValueError as e:
            return {'success': False, 'error': str(e)}
        except Exception as e:
            return {'success': False, 'error': f'Test failed: {str(e)}'}
