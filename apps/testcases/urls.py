from django.urls import path
from . import views

urlpatterns = [
    # 测试用例相关
    path('', views.TestCaseListCreateView.as_view(), name='testcase-list'),
    path('<int:pk>/', views.TestCaseDetailView.as_view(), name='testcase-detail'),
    # Pipeline: 批量创建用例（含嵌套步骤）
    path('bulk-create/', views.TestCaseBulkCreateView.as_view(), name='testcase-bulk-create'),
    # T4: Excel/CSV 批量导入
    path('import-preview/', views.TestCaseImportPreviewView.as_view(), name='testcase-import-preview'),
    path('import-batch/', views.TestCaseImportBatchView.as_view(), name='testcase-import-batch'),
]