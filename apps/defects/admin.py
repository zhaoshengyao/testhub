from django.contrib import admin
from .models import Defect, DefectComment, DefectHistory


@admin.register(Defect)
class DefectAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'project', 'status', 'severity', 'priority', 'created_by', 'assignee', 'created_at')
    list_filter = ('status', 'severity', 'priority', 'category')
    search_fields = ('title', 'description')
    raw_id_fields = ('project', 'testcase', 'test_run_case', 'version', 'created_by', 'assignee')


@admin.register(DefectComment)
class DefectCommentAdmin(admin.ModelAdmin):
    list_display = ('id', 'defect', 'author', 'created_at')
    search_fields = ('content',)


@admin.register(DefectHistory)
class DefectHistoryAdmin(admin.ModelAdmin):
    list_display = ('id', 'defect', 'field', 'old_value', 'new_value', 'changed_by', 'changed_at')
    list_filter = ('field',)
