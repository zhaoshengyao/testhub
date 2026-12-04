from rest_framework import serializers
from .models import Project, ProjectMember, ProjectEnvironment
from apps.users.serializers import UserSerializer

class ProjectSimpleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = ('id', 'name')

class ProjectEnvironmentSerializer(serializers.ModelSerializer):
    # project 由视图 perform_create 注入（URL 路径参数），对外只读，
    # 避免 fields='__all__' 把它判成必填导致 POST 400
    project = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = ProjectEnvironment
        fields = '__all__'

class ProjectMemberSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)
    user_id = serializers.IntegerField(write_only=True)
    
    class Meta:
        model = ProjectMember
        fields = ['id', 'user', 'user_id', 'role', 'joined_at']

class ProjectSerializer(serializers.ModelSerializer):
    owner = UserSerializer(read_only=True)
    members = ProjectMemberSerializer(source='projectmember_set', many=True, read_only=True)
    environments = ProjectEnvironmentSerializer(many=True, read_only=True)
    mock_url = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = ['id', 'name', 'description', 'status', 'category', 'owner', 'members',
                 'environments', 'created_at', 'updated_at',
                 # 方案 B：各测试类型项目并入主表后的专属字段
                 'start_date', 'end_date', 'project_type', 'ui_base_url',
                 'project_key', 'mock_base_url', 'cors_enabled', 'is_public', 'mock_url']
        read_only_fields = ['id', 'created_at', 'updated_at', 'project_key']

    def get_mock_url(self, obj):
        if obj.category != 'mock' or not obj.project_key:
            return ''
        return f'/mock/{obj.project_key}'

class ProjectCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = ['name', 'description', 'status', 'category',
                  'start_date', 'end_date', 'project_type', 'ui_base_url',
                  'mock_base_url', 'cors_enabled', 'is_public']

    def create(self, validated_data):
        validated_data['owner'] = self.context['request'].user
        # project_key 由 Project.save() 在 category='mock' 时自动生成
        return super().create(validated_data)