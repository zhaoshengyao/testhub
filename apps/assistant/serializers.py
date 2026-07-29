from rest_framework import serializers
from .models import AIProviderConfig, AssistantSession, ChatMessage


class AIProviderConfigSerializer(serializers.ModelSerializer):
    provider_display = serializers.CharField(source='get_provider_type_display', read_only=True)

    class Meta:
        model = AIProviderConfig
        fields = ['id', 'provider_type', 'provider_display', 'name', 'api_url', 'api_key',
                  'model_name', 'extra_config', 'is_active', 'created_at', 'updated_at']
        extra_kwargs = {
            'api_key': {'write_only': True}
        }


class AIProviderConfigDetailSerializer(serializers.ModelSerializer):
    """详情序列化器 - 包含 api_key 脱敏"""
    provider_display = serializers.CharField(source='get_provider_type_display', read_only=True)
    api_key_masked = serializers.SerializerMethodField()

    class Meta:
        model = AIProviderConfig
        fields = ['id', 'provider_type', 'provider_display', 'name', 'api_url', 'api_key_masked',
                  'model_name', 'extra_config', 'is_active', 'created_at', 'updated_at']

    def get_api_key_masked(self, obj):
        # 仅告知是否已配置，绝不回显明文或其片段
        return '********' if obj.api_key else ''


class ChatMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChatMessage
        fields = ['id', 'role', 'content', 'conversation_id', 'message_id',
                  'provider_name', 'model_name', 'token_usage', 'created_at']
        read_only_fields = ['conversation_id', 'message_id', 'provider_name',
                            'model_name', 'token_usage', 'created_at']


class AssistantSessionSerializer(serializers.ModelSerializer):
    chat_messages = ChatMessageSerializer(many=True, read_only=True)
    message_count = serializers.SerializerMethodField()

    class Meta:
        model = AssistantSession
        fields = ['id', 'session_id', 'conversation_id', 'title', 'provider_name',
                  'model_name', 'message_count', 'created_at', 'updated_at', 'chat_messages']

    def get_message_count(self, obj):
        return obj.chat_messages.count()


class AssistantSessionCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssistantSession
        fields = ['session_id', 'title']

    def create(self, validated_data):
        validated_data['user'] = self.context['request'].user
        # 自动填充当前激活的 provider 信息
        from .models import AIProviderConfig
        config = AIProviderConfig.get_active_config()
        if config:
            validated_data['provider_name'] = config.provider_type
            validated_data['model_name'] = config.model_name
        return super().create(validated_data)


class AssistantSessionListSerializer(serializers.ModelSerializer):
    """会话列表序列化器 - 不包含消息详情，提高性能"""
    message_count = serializers.SerializerMethodField()

    class Meta:
        model = AssistantSession
        fields = ['id', 'session_id', 'conversation_id', 'title', 'provider_name',
                  'model_name', 'message_count', 'created_at', 'updated_at']

    def get_message_count(self, obj):
        return obj.chat_messages.count()
