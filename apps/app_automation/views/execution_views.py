# -*- coding: utf-8 -*-
"""APP测试执行管理视图"""
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.filters import SearchFilter
from django.db.models import Q
from django_filters.rest_framework import DjangoFilterBackend
from django.utils import timezone
from django.http import FileResponse, Http404, HttpResponse, HttpResponseNotFound
import logging
import os
import re
import mimetypes

from ..models import AppTestExecution, AppExecutionLog
from ..serializers import AppTestExecutionSerializer, AppExecutionLogSerializer
from ..tasks import send_execution_update
from .test_case_views import AppPagination

logger = logging.getLogger(__name__)


class AppTestExecutionViewSet(viewsets.ModelViewSet):
    """APP测试执行记录 ViewSet"""
    queryset = AppTestExecution.objects.all()
    serializer_class = AppTestExecutionSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['status', 'test_case', 'device']
    search_fields = ['test_case__name', 'device__name', 'device__device_id', 'user__username']
    pagination_class = AppPagination
    
    def get_queryset(self):
        queryset = super().get_queryset()

        # 支持 test_suite__isnull 过滤，用于区分单独执行和套件执行
        suite_isnull = self.request.query_params.get('test_suite__isnull')
        if suite_isnull is not None:
            queryset = queryset.filter(test_suite__isnull=(suite_isnull.lower() in ('true', '1')))

        # 支持按项目间接过滤（通过 test_case.project）
        project_id = self.request.query_params.get('project')
        if project_id:
            queryset = queryset.filter(test_case__project_id=project_id)

        search_value = (self.request.query_params.get('search') or '').strip()
        if not search_value:
            return queryset
        return queryset.filter(
            Q(test_case__name__icontains=search_value) |
            Q(device__name__icontains=search_value) |
            Q(device__device_id__icontains=search_value) |
            Q(user__username__icontains=search_value)
        )
    
    @action(detail=False, methods=['get'])
    def ws_status(self, request):
        """检查 WebSocket 是否可用"""
        try:
            import daphne
            from channels.layers import get_channel_layer
            channel_layer = get_channel_layer()
            ws_available = channel_layer is not None and not isinstance(
                channel_layer, type(None)
            )
            # 检查是否通过 ASGI 服务器运行（非 runserver）
            server_type = request.META.get('SERVER_SOFTWARE', '')
            is_asgi = 'daphne' in server_type.lower() or request.META.get('asgi', False)
            return Response({'websocket': ws_available and is_asgi})
        except Exception as exc:
            logger.warning('检查 WebSocket 可用性失败: %s', exc, exc_info=True)
            return Response({'websocket': False})

    @action(detail=True, methods=['get'], url_path='logs')
    def logs(self, request, pk=None):
        """获取执行记录的步骤日志"""
        execution = self.get_object()
        queryset = AppExecutionLog.objects.filter(execution=execution)

        level = request.query_params.get('level')
        if level:
            queryset = queryset.filter(level=level.upper())

        step_index = request.query_params.get('step_index')
        if step_index is not None:
            try:
                queryset = queryset.filter(step_index=int(step_index))
            except ValueError:
                return Response({'error': 'step_index 必须是整数'}, status=status.HTTP_400_BAD_REQUEST)

        start_time = request.query_params.get('start_time')
        end_time = request.query_params.get('end_time')
        if start_time:
            queryset = queryset.filter(timestamp__gte=start_time)
        if end_time:
            queryset = queryset.filter(timestamp__lte=end_time)

        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = AppExecutionLogSerializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = AppExecutionLogSerializer(queryset, many=True)
        return Response({'count': len(serializer.data), 'results': serializer.data})

    @action(detail=True, methods=['post'], url_path='stop')
    def stop(self, request, pk=None):
        """停止执行"""
        execution = self.get_object()

        if execution.status not in ['pending', 'running']:
            return Response({
                'success': False,
                'message': '只能停止待执行或执行中的任务'
            }, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            # 停止 Celery 任务
            if execution.task_id:
                from celery import current_app
                current_app.control.revoke(execution.task_id, terminate=True, signal='SIGTERM')
                logger.info(f"Celery任务已终止: task_id={execution.task_id}")
            
            execution.status = 'stopped'
            execution.finished_at = timezone.now()
            if execution.started_at:
                execution.duration = (execution.finished_at - execution.started_at).total_seconds()
            execution.save()
            send_execution_update(
                execution.id,
                status='stopped',
                progress=execution.progress,
                message='任务已停止',
                report_path=execution.report_path,
                finished_at=execution.finished_at
            )
            
            return Response({
                'success': True,
                'message': '任务已停止'
            })
        except Exception as e:
            logger.error(f"停止任务失败: {str(e)}")
            return Response({
                'success': False,
                'message': f'停止任务失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


def _app_report_inject_token(html, token):
    """在 Allure 报告 HTML 中注入签名 token，使相对静态资源可经鉴权端点加载。"""
    import json as _json
    if token:
        html = html.replace(
            '<head>',
            f'<head>\n<script>window.__REPORT_TOKEN__={_json.dumps(token)};</script>',
            1,
        )

    def _add(m):
        attr, q, url = m.group(1), m.group(2), m.group(3)
        if url.startswith(('http://', 'https://', '//', 'data:', 'blob:')):
            return m.group(0)
        sep = '&' if '?' in url else '?'
        return f'{attr}={q}{url}{sep}token={token}{q}'

    return re.sub(r'(src|href)=(["\'])([^"\']+)\2', _add, html)


def _app_report_fetch_patch(token):
    """返回一段 JS，monkey-patch ``window.fetch`` 给相对 URL 自动追加 token。"""
    import json as _json
    return (
        "(function(){"
        "var tk=" + _json.dumps(token) + ";"
        "var _f=window.fetch?window.fetch.bind(window):null;"
        "window.fetch=function(u,o){"
        " if(typeof u==='string'&&!/^(https?:|data:|blob:|\\/\\/)/.test(u)){"
        "  u+=(u.indexOf('?')>=0?'&':'?')+'token='+tk;"
        " }"
        " return _f?_f(u,o):Promise.reject(new Error('no fetch'));"
        "};"
        "})();"
    )


def serve_report_file(request, execution_id, file_path=''):
    """（鉴权）提供 APP 自动化 Allure 报告文件访问。

    鉴权方式：有效签名 token（``?token=``，由 AppTestExecutionSerializer 生成，1 小时有效）。
    报告文件存放于 ``execution.report_path`` 目录，不挂静态路由，避免被匿名下载。
    子资源经 normpath + 绝对路径前缀校验防目录穿越；``index.html`` 注入 token，
    ``app.js`` 注入 fetch 补丁，使 SPA 运行时动态请求的 data/* 也能通过鉴权。
    """
    from apps.core.security import verify_report_token

    try:
        execution = AppTestExecution.objects.get(id=execution_id)
    except AppTestExecution.DoesNotExist:
        raise Http404("执行记录不存在")

    token = request.GET.get('token')
    if not (token and verify_report_token(token, execution_id, scope='app')):
        return HttpResponse('报告访问被拒绝：缺少或无效 token', status=403)

    if not execution.report_path:
        raise Http404("报告路径不存在")

    report_dir_abs = os.path.abspath(execution.report_path)

    if file_path:
        rel = os.path.normpath(file_path).replace('\\', '/')
        if rel.startswith('/') or rel.startswith('..') or os.path.isabs(rel):
            raise Http404("无效的文件路径")
        target = os.path.abspath(os.path.join(report_dir_abs, rel))
        if target != report_dir_abs and not target.startswith(report_dir_abs + os.sep):
            raise Http404("无效的文件路径")
    else:
        target = os.path.join(report_dir_abs, 'index.html')

    if not os.path.exists(target) or not os.path.isfile(target):
        raise Http404("文件不存在")

    # index.html：注入 token 到相对引用，使后续子资源请求也带 token
    if target.endswith('index.html') and not file_path:
        with open(target, 'rb') as fh:
            content = fh.read().decode('utf-8')
        content = _app_report_inject_token(content, token)
        return HttpResponse(content, content_type='text/html; charset=utf-8')

    # app.js：前置 fetch 补丁，使运行时动态 fetch 的 data/* 也带 token
    if target.endswith('app.js'):
        with open(target, 'rb') as fh:
            js = fh.read().decode('utf-8')
        patched = _app_report_fetch_patch(token) + '\n' + js
        return HttpResponse(patched, content_type='application/javascript; charset=utf-8')

    ctype = _get_content_type(file_path or 'index.html')
    file_handle = open(target, 'rb')
    # Django 的 FileResponse 在响应发送完毕后会自动调用 close() 关闭底层文件句柄
    return FileResponse(file_handle, content_type=ctype)


def _get_content_type(file_path):
    ext = os.path.splitext(file_path)[1].lower()
    content_types = {
        '.html': 'text/html',
        '.js': 'application/javascript',
        '.css': 'text/css',
        '.json': 'application/json',
        '.png': 'image/png',
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
        '.gif': 'image/gif',
        '.svg': 'image/svg+xml',
        '.ico': 'image/x-icon',
        '.woff': 'font/woff',
        '.woff2': 'font/woff2',
        '.ttf': 'font/ttf',
        '.eot': 'application/vnd.ms-fontobject',
        '.txt': 'text/plain',
    }
    return content_types.get(ext, 'application/octet-stream')
