import logging

from rest_framework import serializers
from .models import Defect, DefectComment, DefectHistory
from apps.users.models import User

logger = logging.getLogger(__name__)


class SimpleUserSerializer(serializers.Serializer):
    """简化用户序列化器"""
    id = serializers.IntegerField()
    username = serializers.CharField()
    email = serializers.EmailField(required=False)


class DefectCommentSerializer(serializers.ModelSerializer):
    author = SimpleUserSerializer(read_only=True)
    author_id = serializers.IntegerField(write_only=True, required=False)

    class Meta:
        model = DefectComment
        fields = ['id', 'defect', 'author', 'author_id', 'content', 'created_at']
        read_only_fields = ['id', 'author', 'created_at']

    def create(self, validated_data):
        validated_data['author'] = self.context['request'].user
        return super().create(validated_data)


class DefectHistorySerializer(serializers.ModelSerializer):
    changed_by = SimpleUserSerializer(read_only=True)

    class Meta:
        model = DefectHistory
        fields = ['id', 'defect', 'field', 'old_value', 'new_value', 'changed_by', 'changed_at']
        read_only_fields = ['id', 'changed_by', 'changed_at']


class DefectSerializer(serializers.ModelSerializer):
    """缺陷读取序列化器"""
    created_by = SimpleUserSerializer(read_only=True)
    assignee = SimpleUserSerializer(read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)
    testcase_title = serializers.CharField(source='testcase.title', read_only=True, default='')
    comments = DefectCommentSerializer(many=True, read_only=True)
    comment_count = serializers.SerializerMethodField()

    class Meta:
        model = Defect
        fields = [
            'id', 'title', 'description', 'category',
            'project', 'project_name', 'testcase', 'testcase_title', 'test_run_case', 'version',
            'severity', 'priority', 'status',
            'created_by', 'assignee',
            'environment', 'steps_to_reproduce', 'expected_result', 'actual_result',
            'created_at', 'updated_at', 'resolved_at', 'closed_at',
            'comments', 'comment_count',
        ]
        read_only_fields = ['id', 'created_by', 'created_at', 'updated_at', 'resolved_at', 'closed_at']

    def get_comment_count(self, obj):
        return obj.comments.count()


class DefectCreateSerializer(serializers.ModelSerializer):
    """缺陷创建/更新序列化器"""
    assignee_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    testcase_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    test_run_case_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    version_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = Defect
        fields = [
            'id', 'title', 'description', 'category',
            'project', 'testcase_id', 'test_run_case_id', 'version_id',
            'severity', 'priority', 'status',
            'assignee_id',
            'environment', 'steps_to_reproduce', 'expected_result', 'actual_result',
        ]
        read_only_fields = ['id']

    def create(self, validated_data):
        assignee_id = validated_data.pop('assignee_id', None)
        testcase_id = validated_data.pop('testcase_id', None)
        test_run_case_id = validated_data.pop('test_run_case_id', None)
        version_id = validated_data.pop('version_id', None)

        defect = Defect.objects.create(**validated_data)

        if assignee_id:
            try:
                defect.assignee = User.objects.get(id=assignee_id)
            except User.DoesNotExist:
                pass
        if testcase_id:
            from apps.testcases.models import TestCase
            try:
                defect.testcase = TestCase.objects.get(id=testcase_id)
            except TestCase.DoesNotExist:
                raise serializers.ValidationError({'testcase_id': '关联的测试用例不存在'})
        if test_run_case_id:
            from apps.executions.models import TestRunCase
            try:
                defect.test_run_case = TestRunCase.objects.get(id=test_run_case_id)
            except TestRunCase.DoesNotExist:
                raise serializers.ValidationError({'test_run_case_id': '关联的执行用例不存在'})
        if version_id:
            from apps.versions.models import Version
            try:
                defect.version = Version.objects.get(id=version_id)
            except Version.DoesNotExist:
                raise serializers.ValidationError({'version_id': '关联的版本不存在'})
            except Exception as exc:
                logger.warning('缺陷版本关联失败: %s', exc, exc_info=True)
                raise serializers.ValidationError({'version_id': '版本关联处理异常'})

        defect.save()
        return defect

    def update(self, instance, validated_data):
        assignee_id = validated_data.pop('assignee_id', None)
        testcase_id = validated_data.pop('testcase_id', None)
        test_run_case_id = validated_data.pop('test_run_case_id', None)
        version_id = validated_data.pop('version_id', None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        # 处理关联 FK
        if assignee_id is not None:
            try:
                instance.assignee = User.objects.get(id=assignee_id)
            except User.DoesNotExist:
                raise serializers.ValidationError({'assignee_id': '指派的用户不存在'})
        else:
            instance.assignee = None

        if testcase_id is not None:
            from apps.testcases.models import TestCase
            try:
                instance.testcase = TestCase.objects.get(id=testcase_id)
            except TestCase.DoesNotExist:
                raise serializers.ValidationError({'testcase_id': '关联的测试用例不存在'})

        if test_run_case_id is not None:
            from apps.executions.models import TestRunCase
            try:
                instance.test_run_case = TestRunCase.objects.get(id=test_run_case_id)
            except TestRunCase.DoesNotExist:
                raise serializers.ValidationError({'test_run_case_id': '关联的执行用例不存在'})

        if version_id is not None:
            from apps.versions.models import Version
            try:
                instance.version = Version.objects.get(id=version_id)
            except Version.DoesNotExist:
                raise serializers.ValidationError({'version_id': '关联的版本不存在'})
            except Exception as exc:
                logger.warning('缺陷版本关联失败: %s', exc, exc_info=True)
                raise serializers.ValidationError({'version_id': '版本关联处理异常'})

        instance.save()
        return instance
