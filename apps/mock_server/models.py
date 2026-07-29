from django.db import models
from django.contrib.auth import get_user_model
import uuid
import re

User = get_user_model()


class MockProject(models.Model):
    """Mock项目 - 一组Mock路由的容器"""

    STATUS_CHOICES = [
        ('ACTIVE', '活跃'),
        ('INACTIVE', '停用'),
    ]

    name = models.CharField(max_length=200, verbose_name='项目名称')
    description = models.TextField(blank=True, default='', verbose_name='项目描述')
    project_key = models.CharField(
        max_length=64, unique=True, verbose_name='项目标识',
        help_text='用于URL访问的唯一标识，如 /mock/<project_key>/...'
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ACTIVE', verbose_name='状态')
    base_url = models.CharField(max_length=500, blank=True, default='', verbose_name='基础URL',
                                help_text='未匹配路由时的代理转发地址，留空则返回404')
    cors_enabled = models.BooleanField(default=True, verbose_name='启用CORS',
                                       help_text='允许跨域请求访问Mock服务')
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='owned_mock_projects', verbose_name='负责人')
    members = models.ManyToManyField(User, blank=True, related_name='mock_projects', verbose_name='团队成员')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'mock_projects'
        verbose_name = 'Mock项目'
        verbose_name_plural = 'Mock项目'
        ordering = ['-created_at']

    def __str__(self):
        return self.name

    def generate_project_key(self):
        """生成唯一的项目标识"""
        key = uuid.uuid4().hex[:12]
        while MockProject.objects.filter(project_key=key).exists():
            key = uuid.uuid4().hex[:12]
        return key


class MockRoute(models.Model):
    """Mock路由 - 定义一个URL路径的模拟响应规则"""

    METHOD_CHOICES = [
        ('GET', 'GET'),
        ('POST', 'POST'),
        ('PUT', 'PUT'),
        ('DELETE', 'DELETE'),
        ('PATCH', 'PATCH'),
        ('OPTIONS', 'OPTIONS'),
        ('HEAD', 'HEAD'),
        ('ANY', 'ANY'),
    ]

    CONTENT_TYPE_CHOICES = [
        ('application/json', 'JSON'),
        ('text/html', 'HTML'),
        ('text/plain', '纯文本'),
        ('application/xml', 'XML'),
        ('application/javascript', 'JavaScript'),
        ('application/octet-stream', '二进制流'),
    ]

    project = models.ForeignKey(MockProject, on_delete=models.CASCADE, related_name='routes', verbose_name='所属项目')
    name = models.CharField(max_length=200, verbose_name='路由名称')
    path = models.CharField(max_length=500, verbose_name='请求路径',
                            help_text='URL路径模式，支持路径参数如 /users/:id，支持正则如 /users/\\d+')
    method = models.CharField(max_length=10, choices=METHOD_CHOICES, default='GET', verbose_name='请求方法')
    status_code = models.IntegerField(default=200, verbose_name='响应状态码')
    content_type = models.CharField(max_length=50, choices=CONTENT_TYPE_CHOICES, default='application/json',
                                    verbose_name='响应内容类型')
    response_headers = models.JSONField(default=dict, verbose_name='响应头',
                                        help_text='自定义响应头，格式为 {"key": "value"}')
    response_body = models.TextField(blank=True, default='', verbose_name='响应体',
                                     help_text='响应内容，支持模板变量 {{request.path}}、{{request.body.xxx}}、{{request.query.xxx}}、{{request.header.xxx}}')
    latency_ms = models.IntegerField(default=0, verbose_name='模拟延迟(ms)',
                                     help_text='模拟网络延迟，0表示无延迟')
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    priority = models.IntegerField(default=0, verbose_name='匹配优先级',
                                   help_text='数字越大优先级越高，相同优先级按创建时间倒序')
    description = models.TextField(blank=True, default='', verbose_name='路由描述')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'mock_routes'
        verbose_name = 'Mock路由'
        verbose_name_plural = 'Mock路由'
        ordering = ['-priority', '-created_at']

    def __str__(self):
        return f'{self.method} {self.path} → {self.status_code}'

    def match_path(self, request_path):
        """检查请求路径是否匹配此路由"""
        route_path = self.path.strip('/')
        req_path = request_path.strip('/')

        # 防御 ReDoS：限制用户正则与请求路径长度，避免灾难性回溯
        if len(req_path) > 2000 or len(route_path) > 200:
            return False

        # 处理路径参数 :param → 正则捕获组
        pattern = route_path
        # 替换 :param 为正则捕获组
        pattern = re.sub(r':(\w+)', r'(?P<\1>[^/]+)', pattern)

        # 如果路径本身是正则（以 ^ 开头或包含正则特殊字符且无 :param）
        if route_path.startswith('^') or route_path.startswith('('):
            # 用户直接写正则。防御灾难性回溯（review P3-5）：
            # 拒绝「量词作用于内部含量词的分组」模式，如 (a+)+ / (a*)* / (a+){2,}，
            # 该类嵌套量词是 ReDoS 回溯爆炸的典型形态。
            if re.search(r'\([^()]*[+*][^()]*\)\s*[+*{]', route_path):
                return False
            try:
                regex = re.compile(route_path)
                match = regex.search(req_path)
                return match is not None
            except re.error:
                return False

        # 标准模式匹配
        try:
            regex = re.compile(f'^{pattern}$')
            match = regex.match(req_path)
            return match is not None
        except re.error:
            # 回退到简单字符串匹配
            return route_path == req_path

    def extract_path_params(self, request_path):
        """从请求路径中提取路径参数"""
        route_path = self.path.strip('/')
        req_path = request_path.strip('/')

        pattern = re.sub(r':(\w+)', r'(?P<\1>[^/]+)', route_path)
        try:
            regex = re.compile(f'^{pattern}$')
            match = regex.match(req_path)
            if match:
                return match.groupdict()
        except re.error:
            pass
        return {}

    def render_response(self, request_path_params=None, request_query=None,
                        request_body=None, request_headers=None):
        """渲染响应体，替换模板变量"""
        body = self.response_body
        if not body:
            return body

        # 替换路径参数 {{request.param.xxx}}
        if request_path_params:
            for key, value in request_path_params.items():
                body = body.replace(f'{{{{request.param.{key}}}}}', str(value))

        # 替换查询参数 {{request.query.xxx}}
        if request_query:
            for key, value in request_query.items():
                body = body.replace(f'{{{{request.query.{key}}}}}', str(value))

        # 替换请求头 {{request.header.xxx}}
        if request_headers:
            for key, value in request_headers.items():
                # header key 转小写匹配
                body = body.replace(f'{{{{request.header.{key.lower()}}}}}', str(value))
                body = body.replace(f'{{{{request.header.{key}}}}}', str(value))

        # 替换请求体 {{request.body.xxx}}
        if request_body:
            try:
                import json
                body_data = json.loads(request_body) if isinstance(request_body, str) else request_body
                if isinstance(body_data, dict):
                    for key, value in body_data.items():
                        body = body.replace(f'{{{{request.body.{key}}}}}', str(value))
            except (json.JSONDecodeError, TypeError):
                pass

        return body


class MockLog(models.Model):
    """Mock请求日志 - 记录每次Mock请求的详细信息"""

    project = models.ForeignKey(MockProject, on_delete=models.CASCADE, related_name='logs', verbose_name='所属项目')
    route = models.ForeignKey(MockRoute, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='logs', verbose_name='匹配路由')
    request_method = models.CharField(max_length=10, verbose_name='请求方法')
    request_path = models.CharField(max_length=500, verbose_name='请求路径')
    request_headers = models.JSONField(default=dict, verbose_name='请求头')
    request_body = models.TextField(blank=True, default='', verbose_name='请求体')
    request_query_params = models.JSONField(default=dict, verbose_name='查询参数')
    response_status = models.IntegerField(verbose_name='响应状态码')
    response_headers = models.JSONField(default=dict, verbose_name='响应头')
    response_body = models.TextField(blank=True, default='', verbose_name='响应体')
    matched = models.BooleanField(default=False, verbose_name='是否匹配到路由')
    latency_ms = models.IntegerField(default=0, verbose_name='实际延迟(ms)')
    ip_address = models.GenericIPAddressField(null=True, blank=True, verbose_name='请求IP')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='请求时间')

    class Meta:
        db_table = 'mock_logs'
        verbose_name = 'Mock日志'
        verbose_name_plural = 'Mock日志'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.request_method} {self.request_path} → {self.response_status}'
