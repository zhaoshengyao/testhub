from rest_framework import serializers
from .models import TestCase, TestCaseStep, TestCaseAttachment, TestCaseComment
from apps.users.serializers import UserSerializer
from apps.versions.serializers import VersionSimpleSerializer

class TestCaseStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = TestCaseStep
        fields = '__all__'

class TestCaseStepWriteSerializer(serializers.ModelSerializer):
    """用于嵌套写入步骤（pipeline bulk-create 使用）"""
    class Meta:
        model = TestCaseStep
        fields = ['step_number', 'action', 'expected']
        extra_kwargs = {
            'expected': {'allow_blank': True, 'required': False},
            'action': {'allow_blank': True},
        }

class TestCaseWithStepsSerializer(serializers.ModelSerializer):
    """批量创建用例（含嵌套步骤），pipeline 和 case_parser 采纳使用。

    注意:
    - TestCase.author 是必填 FK（on_delete=CASCADE，无 null），必须纳入字段并在写入时提供
    - TestCase.title / expected_result 没有 blank=True，DRF 默认 allow_blank=False，
      extra_kwargs 放宽为允许空字符串以兼容 AI 生成可能缺值的场景
    """
    step_details = TestCaseStepWriteSerializer(many=True, required=False)

    class Meta:
        model = TestCase
        fields = ['id', 'project', 'author', 'title', 'description', 'preconditions',
                  'expected_result', 'priority', 'test_type', 'status', 'step_details']
        extra_kwargs = {
            'title': {'allow_blank': True},
            'expected_result': {'allow_blank': True, 'required': False},
            'description': {'required': False, 'allow_blank': True},
            'preconditions': {'required': False, 'allow_blank': True},
        }

    def create(self, validated_data):
        steps_data = validated_data.pop('step_details', [])
        tc = TestCase.objects.create(**validated_data)
        for step_data in steps_data:
            TestCaseStep.objects.create(testcase=tc, **step_data)
        return tc

class TestCaseAttachmentSerializer(serializers.ModelSerializer):
    uploaded_by = UserSerializer(read_only=True)
    
    class Meta:
        model = TestCaseAttachment
        fields = '__all__'

class TestCaseCommentSerializer(serializers.ModelSerializer):
    author = UserSerializer(read_only=True)
    
    class Meta:
        model = TestCaseComment
        fields = '__all__'

class ProjectSimpleSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()

class TestCaseSerializer(serializers.ModelSerializer):
    author = UserSerializer(read_only=True)
    assignee = UserSerializer(read_only=True)
    project = ProjectSimpleSerializer(read_only=True)
    versions = VersionSimpleSerializer(many=True, read_only=True)
    step_details = TestCaseStepSerializer(many=True, read_only=True)
    attachments = TestCaseAttachmentSerializer(many=True, read_only=True)
    comments = TestCaseCommentSerializer(many=True, read_only=True)
    
    class Meta:
        model = TestCase
        fields = '__all__'
        read_only_fields = ['id', 'created_at', 'updated_at']

class TestCaseListSerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()
    assignee = serializers.SerializerMethodField()
    project = serializers.SerializerMethodField()
    versions = serializers.SerializerMethodField()
    
    class Meta:
        model = TestCase
        fields = [
            'id', 'title', 'description', 'preconditions', 'steps', 'expected_result',
            'priority', 'test_type',
            'author', 'assignee', 'project', 'versions', 'tags', 'created_at', 'updated_at'
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']
    
    def get_author(self, obj):
        return {'id': obj.author.id, 'username': obj.author.username} if obj.author else None
    
    def get_assignee(self, obj):
        return {'id': obj.assignee.id, 'username': obj.assignee.username} if obj.assignee else None
    
    def get_project(self, obj):
        return {'id': obj.project.id, 'name': obj.project.name} if obj.project else None
    
    def get_versions(self, obj):
        return [{'id': v.id, 'name': v.name, 'is_baseline': v.is_baseline} for v in obj.versions.all()]

class TestCaseCreateSerializer(serializers.ModelSerializer):
    project_id = serializers.IntegerField(required=False, allow_null=True, help_text="项目ID，可选")
    version_ids = serializers.ListField(
        child=serializers.IntegerField(), 
        required=False, 
        allow_empty=True,
        help_text="关联版本ID列表"
    )
    
    class Meta:
        model = TestCase
        fields = [
            'title', 'description', 'preconditions', 'steps', 'expected_result',
            'priority', 'test_type', 'tags', 'project_id', 'version_ids'
        ]
    
    def create(self, validated_data):
        version_ids = validated_data.pop('version_ids', [])
        # project_id会在视图的perform_create中处理
        validated_data.pop('project_id', None)

        testcase = super().create(validated_data)

        # 设置版本关联
        if version_ids:
            testcase.versions.set(version_ids)

        # 若只提供了扁平步骤文本，自动拆分为结构化步骤，
        # 使 AI 采纳（直写）与后端批量采纳产出一致的用例模板
        steps_text = validated_data.get('steps', '')
        if steps_text:
            try:
                from apps.requirement_analysis.case_parser import split_steps_text
                for step_data in split_steps_text(steps_text):
                    TestCaseStep.objects.create(
                        testcase=testcase,
                        step_number=step_data['step_number'],
                        action=step_data['action'],
                        expected=step_data.get('expected', '')
                    )
            except Exception:
                # 步骤拆分失败不应阻断用例创建
                pass

        return testcase

class TestCaseUpdateSerializer(serializers.ModelSerializer):
    project_id = serializers.IntegerField(required=False, allow_null=True, help_text="项目ID，可选")
    version_ids = serializers.ListField(
        child=serializers.IntegerField(), 
        required=False, 
        allow_empty=True,
        help_text="关联版本ID列表"
    )
    
    class Meta:
        model = TestCase
        fields = [
            'title', 'description', 'preconditions', 'steps', 'expected_result',
            'priority', 'test_type', 'tags', 'project_id', 'version_ids'
        ]
    
    def update(self, instance, validated_data):
        version_ids = validated_data.pop('version_ids', None)
        # project_id会在视图中处理
        validated_data.pop('project_id', None)
        
        instance = super().update(instance, validated_data)
        
        # 更新版本关联
        if version_ids is not None:
            instance.versions.set(version_ids)

        return instance

