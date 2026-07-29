from rest_framework import serializers
from django.contrib.auth import get_user_model
from .models import VariableGroup, Variable
from apps.api_testing.crypto import VariableCrypto, mask_secret_variables, encrypt_secret_variables

User = get_user_model()


class VariableGroupSerializer(serializers.ModelSerializer):
    created_by_name = serializers.CharField(source='created_by.username', read_only=True, default=None)
    variable_count = serializers.SerializerMethodField()

    class Meta:
        model = VariableGroup
        fields = ['id', 'project', 'name', 'description', 'scope', 'created_by', 'created_by_name',
                  'variable_count', 'created_at', 'updated_at']
        read_only_fields = ['created_by', 'created_at', 'updated_at']

    def get_variable_count(self, obj):
        return obj.variables.filter(is_active=True).count()

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        return super().create(validated_data)


class VariableSerializer(serializers.ModelSerializer):
    created_by_name = serializers.CharField(source='created_by.username', read_only=True, default=None)
    group_name = serializers.CharField(source='group.name', read_only=True)
    scope = serializers.CharField(source='group.scope', read_only=True)

    class Meta:
        model = Variable
        fields = ['id', 'group', 'group_name', 'scope', 'key', 'value', 'type',
                  'description', 'is_active', 'created_by', 'created_by_name',
                  'created_at', 'updated_at']
        read_only_fields = ['created_by', 'created_at', 'updated_at']
        extra_kwargs = {
            'value': {'write_only': False},  # value readable but masked for secrets
        }

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        # Encrypt secret values
        if validated_data.get('type') == 'secret':
            crypto = VariableCrypto()
            validated_data['value'] = crypto.encrypt(validated_data['value'])
        return super().create(validated_data)

    def update(self, instance, validated_data):
        # Handle secret value update: keep original if masked
        new_type = validated_data.get('type', instance.type)
        new_value = validated_data.get('value')

        if new_type == 'secret':
            crypto = VariableCrypto()
            if new_value and new_value != '********':
                validated_data['value'] = crypto.encrypt(new_value)
            elif not new_value or new_value == '********':
                # Keep original encrypted value
                validated_data.pop('value', None)
        # If type changed from secret to string, decrypt the original value
        if instance.type == 'secret' and new_type != 'secret':
            crypto = VariableCrypto()
            validated_data.setdefault('value', crypto.decrypt(instance.value))

        validated_data['created_by'] = self.context['request'].user
        return super().update(instance, validated_data)

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        # Mask secret values in response
        if instance.type == 'secret':
            ret['value'] = '********'
        return ret


class VariableBulkItemSerializer(serializers.Serializer):
    """批量更新中的单个变量项"""
    key = serializers.CharField()
    group_id = serializers.IntegerField(required=False, allow_null=True)
    value = serializers.CharField(required=False, allow_blank=True, default='')
    type = serializers.CharField(default='string')
    description = serializers.CharField(required=False, allow_blank=True, default='')


class VariableBulkUpdateSerializer(serializers.Serializer):
    """批量更新变量"""
    variables = serializers.ListField(
        child=VariableBulkItemSerializer(),
        allow_empty=False,
    )
