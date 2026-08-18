"""Mock服务器引擎 - 处理Mock请求匹配和响应"""

import json
import time
import logging
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from .models import MockRoute, MockLog

logger = logging.getLogger(__name__)


def handle_mock_request(request, project_key, sub_path):
    """
    处理Mock请求的核心引擎

    Args:
        request: Django HttpRequest 对象
        project_key: Mock项目标识
        sub_path: 项目key后的子路径

    Returns:
        Django HttpResponse 对象
    """
    from apps.projects.models import Project
    from .models import MockRoute, MockLog

    # 查找项目（方案 B：Mock 项目统一落在主 Project 表，category='mock'）
    project = Project.objects.filter(
        project_key=project_key, category='mock'
    ).select_related('owner').first()

    if not project:
        return JsonResponse({
            'error': 'Mock项目不存在',
            'project_key': project_key,
            'message': f'未找到标识为 "{project_key}" 的Mock项目，请检查URL是否正确'
        }, status=404)

    if project.status != 'active':
        return JsonResponse({
            'error': 'Mock项目已停用',
            'project_key': project_key,
            'project_name': project.name,
            'message': '该项目当前处于停用状态，请联系管理员启用'
        }, status=403)

    # 提取请求信息
    request_method = request.method.upper()
    request_path = sub_path.strip('/')
    request_headers = _extract_headers(request)
    request_body = _extract_body(request)
    request_query = _extract_query_params(request)
    ip_address = _get_client_ip(request)

    # 匹配路由
    matched_route = None
    path_params = {}

    routes = MockRoute.objects.filter(
        project=project, is_active=True
    ).order_by('-priority', '-created_at')

    for route in routes:
        # 方法匹配
        if route.method != 'ANY' and route.method != request_method:
            continue
        # 路径匹配
        if route.match_path(request_path):
            matched_route = route
            path_params = route.extract_path_params(request_path)
            break

    # 构建响应
    if matched_route:
        # 模拟延迟
        if matched_route.latency_ms > 0:
            time.sleep(matched_route.latency_ms / 1000.0)

        # 渲染响应体
        rendered_body = matched_route.render_response(
            request_path_params=path_params,
            request_query=request_query,
            request_body=request_body,
            request_headers=request_headers,
        )

        # 合并响应头
        response_headers = dict(matched_route.response_headers or {})
        if project.cors_enabled:
            response_headers.update(_cors_headers(request))

        # 根据内容类型创建响应
        response = _create_response(
            status_code=matched_route.status_code,
            content_type=matched_route.content_type,
            body=rendered_body,
            headers=response_headers,
        )

        # 记录日志
        _create_log(
            project=project,
            route=matched_route,
            request_method=request_method,
            request_path=request_path,
            request_headers=request_headers,
            request_body=request_body,
            request_query=request_query,
            response_status=matched_route.status_code,
            response_headers=response_headers,
            response_body=rendered_body,
            matched=True,
            latency_ms=matched_route.latency_ms,
            ip_address=ip_address,
        )

        return response

    else:
        # 未匹配到路由
        if project.mock_base_url:
            # 未匹配但配置了上游 base_url：返回通用 404，不向调用方泄露内部 base_url
            return JsonResponse({
                'error': '路由未匹配',
                'message': f'请求 {request_method} /mock/{project_key}/{request_path} 未匹配任何Mock路由',
                'available_routes': _get_available_routes_summary(project),
            }, status=404)

        # 默认404响应
        if project.cors_enabled:
            headers = _cors_headers(request)
        else:
            headers = {}

        response_data = {
            'error': '路由未匹配',
            'message': f'请求 {request_method} /mock/{project_key}/{request_path} 未匹配任何Mock路由',
            'available_routes': _get_available_routes_summary(project),
        }

        response = JsonResponse(response_data, status=404)
        for key, value in headers.items():
            response[key] = value

        # 记录日志（未匹配）
        _create_log(
            project=project,
            route=None,
            request_method=request_method,
            request_path=request_path,
            request_headers=request_headers,
            request_body=request_body,
            request_query=request_query,
            response_status=404,
            response_headers=headers,
            response_body=json.dumps(response_data),
            matched=False,
            latency_ms=0,
            ip_address=ip_address,
        )

        return response


def _extract_headers(request):
    """提取请求头"""
    headers = {}
    for key, value in request.META.items():
        if key.startswith('HTTP_'):
            # HTTP_CONTENT_TYPE → Content-Type
            header_name = key[5:].replace('_', '-').lower()
            headers[header_name] = value
    # 特殊头
    headers['content-type'] = request.META.get('CONTENT_TYPE', '')
    headers['content-length'] = request.META.get('CONTENT_LENGTH', '')
    return headers


def _extract_body(request):
    """提取请求体"""
    try:
        return request.body.decode('utf-8') if request.body else ''
    except UnicodeDecodeError:
        return ''


def _extract_query_params(request):
    """提取查询参数"""
    return dict(request.GET)


def _get_client_ip(request):
    """获取客户端IP"""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        return x_forwarded_for.split(',')[0].strip()
    ip = request.META.get('REMOTE_ADDR', '')
    return ip if ip else None


def _cors_headers(request):
    """生成CORS响应头"""
    origin = request.META.get('HTTP_ORIGIN', '*')
    return {
        'Access-Control-Allow-Origin': origin,
        'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE, PATCH, OPTIONS, HEAD',
        'Access-Control-Allow-Headers': 'Content-Type, Authorization, X-Requested-With',
        'Access-Control-Max-Age': '86400',
    }


def _create_response(status_code, content_type, body, headers):
    """创建HTTP响应"""
    if content_type == 'application/json':
        try:
            # 尝试解析为JSON确保格式正确
            json_data = json.loads(body) if body else {}
            response = JsonResponse(json_data, status=status_code, safe=False)
        except (json.JSONDecodeError, TypeError):
            # 如果不是有效JSON，按原始文本返回
            response = HttpResponse(body, status=status_code, content_type=content_type)
    else:
        response = HttpResponse(body or '', status=status_code, content_type=content_type)

    for key, value in headers.items():
        response[key] = value

    return response


def _get_available_routes_summary(project):
    """获取项目可用路由概要"""
    routes = MockRoute.objects.filter(project=project, is_active=True).order_by('-priority', '-created_at')[:20]
    return [
        {
            'method': route.method,
            'path': route.path,
            'status_code': route.status_code,
            'name': route.name,
        }
        for route in routes
    ]


def _create_log(project, route, request_method, request_path, request_headers,
                request_body, request_query, response_status, response_headers,
                response_body, matched, latency_ms, ip_address):
    """创建请求日志"""
    try:
        # 确保必要字段有值
        if not request_method:
            request_method = 'GET'
        if not request_path:
            request_path = '/'
        MockLog.objects.create(
            project=project,
            route=route,
            request_method=request_method,
            request_path=request_path,
            request_headers=request_headers if request_headers else {},
            request_body=(request_body or '')[:5000],
            request_query_params=request_query if request_query else {},
            response_status=response_status,
            response_headers=response_headers if response_headers else {},
            response_body=(response_body or '')[:5000],
            matched=matched,
            latency_ms=latency_ms or 0,
            ip_address=ip_address if ip_address else None,
        )
    except Exception as e:
        import traceback
        logger.warning(f'创建Mock日志失败: {e}\n{traceback.format_exc()}')
