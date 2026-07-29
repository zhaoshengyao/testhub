from rest_framework import serializers
from .models import TestReport, ReportTemplate


class TestReportSerializer(serializers.ModelSerializer):
    generated_by_name = serializers.CharField(source='generated_by.username', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)

    class Meta:
        model = TestReport
        fields = ['id', 'project', 'project_name', 'name', 'report_type',
                  'execution', 'summary', 'content', 'generated_by', 'generated_by_name',
                  'created_at']
        read_only_fields = ['id', 'generated_by', 'created_at']


class ReportTemplateSerializer(serializers.ModelSerializer):
    created_by_name = serializers.CharField(source='created_by.username', read_only=True)

    class Meta:
        model = ReportTemplate
        fields = ['id', 'name', 'description', 'template_config', 'is_default',
                  'created_by', 'created_by_name', 'created_at']
        read_only_fields = ['id', 'created_at']
