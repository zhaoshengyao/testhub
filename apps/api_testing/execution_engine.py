import copy
import json
import re
import time
import logging
from urllib.parse import urljoin

import requests
from django.utils import timezone

from .models import RequestHistory, TestExecution
from apps.core.security import validate_ssrf_url, UnsafeUrlScheme
from apps.core.variable_resolver import VariableResolver

logger = logging.getLogger(__name__)


MASKED_KEYS = {
    'token', 'authorization', 'cookie', 'password', 'secret', 'api_key',
    'access_token', 'refresh_token', '密钥', '密码', 'pwd', 'secret_key',
    'app_secret', 'client_secret', 'private_key', 'session_id'
}


class ExecutionContext:
    def __init__(self, env=None, runtime=None, step=None, var=None, verify_ssl=True):
        self.env = self._normalize_mapping(env or {})
        self.runtime = self._normalize_mapping(runtime or {})
        self.step = self._normalize_mapping(step or {})
        self.var = self._normalize_mapping(var or {})
        # TLS 校验开关：默认 True（安全默认）。from_environment 会读取环境的
        # verify_ssl；其他构造点（shim/临时 ctx）保持默认校验。
        self.verify_ssl = verify_ssl

    @classmethod
    def from_environment(cls, environment, project_id=None):
        variables = environment.variables if environment and environment.variables else {}
        global_vars = cls._load_global_variables(project_id)
        # ProjectEnvironmentShim 等适配器不带 verify_ssl，用 getattr 兜底为 True。
        verify_ssl = getattr(environment, 'verify_ssl', True) if environment else True
        return cls(env=variables, var=global_vars, verify_ssl=verify_ssl)

    @classmethod
    def _load_global_variables(cls, project_id=None):
        """从 apps/variables 加载全局变量，合并到 var 作用域"""
        try:
            from apps.variables.models import Variable, VariableGroup
            from apps.api_testing.crypto import VariableCrypto
            from django.db.models import Q

            crypto = VariableCrypto()
            queryset = Variable.objects.filter(is_active=True).select_related('group')

            if project_id:
                queryset = queryset.filter(
                    Q(group__scope='GLOBAL') |
                    Q(group__project_id=project_id)
                ).distinct()
            else:
                queryset = queryset.filter(group__scope='GLOBAL')

            result = {}
            for v in queryset:
                val = v.value
                if v.type == 'secret':
                    try:
                        val = crypto.decrypt(val)
                    except Exception:
                        val = ''
                elif v.type == 'number':
                    try:
                        val = float(val) if '.' in val else int(val)
                    except (ValueError, TypeError):
                        pass
                elif v.type == 'boolean':
                    val = val.lower() in ('true', '1', 'yes')
                result[v.key] = val
            return result
        except Exception:
            logger.warning("Failed to load global variables, skipping")
            return {}

    def set_runtime_variables(self, variables):
        normalized = self._normalize_mapping(variables or {})
        self.runtime.update(normalized)
        return normalized

    def set_step_variables(self, variables):
        self.step = self._normalize_mapping(variables or {})

    def resolve_reference(self, expression):
        expression = (expression or '').strip()
        if not expression:
            return ''

        parts = expression.split('.')
        if parts[0] in {'env', 'runtime', 'step', 'var'}:
            base_name = parts[0]
            path = parts[1:]
            base = getattr(self, base_name, {})
            return self._walk_path(base, path)

        direct = self._lookup_legacy(expression)
        if direct is not None:
            return direct

        root_name = parts[0]
        remainder = parts[1:]
        for scope in (self.step, self.runtime, self.var, self.env):
            if root_name in scope:
                return self._walk_path(scope[root_name], remainder)
        return None

    def resolved_variables(self):
        return {
            'env': self.snapshot_scope(self.env),
            'runtime': self.snapshot_scope(self.runtime),
            'step': self.snapshot_scope(self.step),
            'var': self.snapshot_scope(self.var),
        }

    def snapshot(self):
        return {
            'env': self.snapshot_scope(self.env),
            'runtime': self.snapshot_scope(self.runtime),
            'step': self.snapshot_scope(self.step),
            'var': self.snapshot_scope(self.var),
        }

    def snapshot_scope(self, scope):
        return self._mask_value(copy.deepcopy(scope))

    def _lookup_legacy(self, key):
        for scope in (self.step, self.runtime, self.var, self.env):
            if key in scope:
                return scope[key]
        return None

    def _normalize_mapping(self, value):
        if not isinstance(value, dict):
            return value

        normalized = {}
        for key, item in value.items():
            normalized[key] = self._normalize_value(item)
        return normalized

    def _normalize_value(self, value):
        if isinstance(value, dict):
            # 兼容新版 {value, type} 变量结构
            if 'value' in value and 'type' in value:
                from apps.api_testing.crypto import VariableCrypto
                raw = value.get('value') or ''
                if value.get('type') == 'secret' and raw:
                    try:
                        return VariableCrypto().decrypt(raw)
                    except Exception:
                        # 解密失败不返回密文，记录日志并返回空字符串
                        logging.getLogger(__name__).warning(
                            "VariableCrypto.decrypt failed, skipped returning plaintext"
                        )
                        return ''
                return raw
            # 兼容旧版 currentValue/initialValue
            if 'currentValue' in value or 'initialValue' in value:
                return value.get('currentValue') or value.get('initialValue') or ''
            return {k: self._normalize_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._normalize_value(item) for item in value]
        return value

    def _walk_path(self, value, path):
        current = value
        for part in path:
            if isinstance(current, dict):
                current = current.get(part)
            elif isinstance(current, list) and part.isdigit():
                index = int(part)
                current = current[index] if 0 <= index < len(current) else None
            else:
                return None
        return current

    def _mask_value(self, value, key_name=''):
        if isinstance(value, dict):
            masked = {}
            for key, item in value.items():
                masked[key] = self._mask_value(item, key)
            return masked
        if isinstance(value, list):
            return [self._mask_value(item, key_name) for item in value]
        if key_name and key_name.lower() in {k.lower() for k in MASKED_KEYS} and value not in (None, ''):
            return '***'
        return value


class ApiExecutionEngine:
    variable_pattern = re.compile(r'\{\{\s*([^{}]+?)\s*\}\}')

    def __init__(self):
        self.resolver = VariableResolver()

    def execute_test_suite(self, test_suite, executed_by, execution=None, environment=None):
        execution = execution or TestExecution.objects.create(
            test_suite=test_suite,
            status='RUNNING',
            start_time=timezone.now(),
            executed_by=executed_by,
        )
        environment = environment or test_suite.environment
        suite_requests = test_suite.testsuiterequest_set.filter(enabled=True).order_by('order')
        execution.total_requests = suite_requests.count()
        execution.save(update_fields=['total_requests'])

        # 从 test_suite 的 project 获取 project_id，合并全局变量
        project_id = None
        try:
            if test_suite.project:
                project_id = test_suite.project_id
        except Exception:
            pass

        context = ExecutionContext.from_environment(environment, project_id=project_id)
        results = []
        passed_count = 0
        failed_count = 0

        for suite_request in suite_requests:
            result = self.execute_suite_step(
                suite_request=suite_request,
                environment=environment,
                executed_by=executed_by,
                context=context,
            )
            results.append(result)
            if result.get('passed'):
                passed_count += 1
            else:
                failed_count += 1
                if not test_suite.continue_on_failure:
                    break

        execution.end_time = timezone.now()
        execution.passed_requests = passed_count
        execution.failed_requests = failed_count
        execution.status = 'COMPLETED' if failed_count == 0 else 'FAILED'
        execution.results = results
        execution.context_snapshot = context.snapshot()
        execution.save()

        return {
            'success': failed_count == 0,
            'execution': execution,
            'results': results,
            'passed_count': passed_count,
            'failed_count': failed_count,
            'total_count': execution.total_requests,
            'context_snapshot': execution.context_snapshot,
        }

    def execute_api_request(self, api_request, environment, executed_by, runtime_context=None, overrides=None, project_id=None):
        context = runtime_context or ExecutionContext.from_environment(environment, project_id=project_id)
        rendered = self.render_request(api_request, context, overrides=overrides)
        response, response_time = self.send_request(rendered['request_kwargs'])
        assertions_results = self.run_assertions(
            response,
            overrides.get('assertions') if overrides else api_request.assertions,
            response_time,
        )
        response_payload = self.build_response_payload(response)
        
        extractors = overrides.get('extractors') if overrides else None
        extractor_results = []
        extracted_variables = {}
        if extractors:
            extractor_results, extracted_variables = self.run_extractors(
                response=response,
                response_payload=response_payload,
                extractors=extractors,
            )
        
        history = self.record_history(
            api_request=api_request,
            environment=environment,
            executed_by=executed_by,
            rendered=rendered,
            response_payload=response_payload,
            response=response,
            response_time=response_time,
            assertions_results=assertions_results,
            extracted_variables=extracted_variables,
            extractor_results=extractor_results,
        )
        return {
            'success': True,
            'history': history,
            'response': response,
            'response_time': response_time,
            'assertions_results': assertions_results,
            'response_data': response_payload,
            'rendered': rendered,
            'extractor_results': extractor_results,
            'extracted_variables': extracted_variables,
        }

    def execute_suite_step(self, suite_request, environment, executed_by, context):
        api_request = suite_request.request
        try:
            context.set_step_variables({
                'request_id': api_request.id,
                'request_name': api_request.name,
                'suite_request_id': suite_request.id,
                'order': suite_request.order,
            })
            rendered = self.render_request(api_request, context)
            response, response_time = self.send_request(rendered['request_kwargs'])
            assertions_results = self.run_assertions(response, api_request.assertions, response_time)
            suite_assertions_results = self.run_assertions(response, self.normalize_suite_assertions(suite_request.assertions), response_time)
            response_payload = self.build_response_payload(response)
            extractor_results, extracted_variables = self.run_extractors(
                response=response,
                response_payload=response_payload,
                extractors=suite_request.extractors,
            )
            context.set_runtime_variables(extracted_variables)

            all_assertions_results = assertions_results + suite_assertions_results
            passed = all(item.get('passed', True) for item in all_assertions_results)
            extractor_errors = [item for item in extractor_results if item.get('required') and not item.get('success')]
            if extractor_errors:
                passed = False

            error_message = ''
            if not passed:
                first_failure = next((item for item in all_assertions_results if not item.get('passed', True)), None)
                if first_failure:
                    error_message = first_failure.get('error') or f"Assertion failed: {first_failure.get('name', first_failure.get('type', 'unknown'))}"
                elif extractor_errors:
                    error_message = extractor_errors[0].get('error') or f"Extractor failed: {extractor_errors[0].get('target')}"

            self.record_history(
                api_request=api_request,
                environment=environment,
                executed_by=executed_by,
                rendered=rendered,
                response_payload=response_payload,
                response=response,
                response_time=response_time,
                assertions_results=all_assertions_results,
                extracted_variables=extracted_variables,
                extractor_results=extractor_results,
                error_message=error_message,
            )

            return {
                'name': api_request.name,
                'method': rendered['method'],
                'url': rendered['url'],
                'status_code': response.status_code,
                'response_time': response_time,
                'passed': passed,
                'error': error_message,
                'assertions_results': all_assertions_results,
                'extracted_variables': context.snapshot_scope(extracted_variables),
                'extractor_results': extractor_results,
            }
        except Exception as exc:
            rendered = {
                'method': api_request.method,
                'url': api_request.url,
                'headers': api_request.headers or {},
                'params': api_request.params or {},
                'body': api_request.body or {},
                'body_type': (api_request.body or {}).get('type', 'none') if isinstance(api_request.body, dict) else 'none',
                'resolved_variables': context.resolved_variables(),
            }
            self.record_history(
                api_request=api_request,
                environment=environment,
                executed_by=executed_by,
                rendered=rendered,
                response_payload=None,
                response=None,
                response_time=None,
                assertions_results=[],
                extracted_variables={},
                extractor_results=[],
                error_message=str(exc),
            )
            return {
                'name': api_request.name,
                'method': rendered['method'],
                'url': rendered['url'],
                'passed': False,
                'error': str(exc),
                'assertions_results': [],
                'extracted_variables': {},
                'extractor_results': [],
            }

    def render_request(self, api_request, context, overrides=None):
        overrides = overrides or {}
        method = overrides.get('method', api_request.method)
        request_url = overrides.get('url', api_request.url)
        request_headers = overrides.get('headers', api_request.headers) or {}
        request_params = overrides.get('params', api_request.params) or {}
        request_body = overrides.get('body', api_request.body) or {}

        url = self.resolve_value(request_url or '', context)
        # 相对路径自动拼接 env.variables.base_url
        url = self._resolve_relative_url(url, context)
        headers = self.render_headers(request_headers, context)
        params = self.render_mapping(request_params, context)
        body_type, body_data, request_kwargs = self.render_body(method, request_body, context)

        request_kwargs.update({
            'method': method,
            'url': url,
            'headers': headers,
            'params': params,
            'timeout': 30,
            # 由环境的 verify_ssl 决定（自签名测试环境可显式关闭）；默认 True。
            'verify': context.verify_ssl,
            'allow_redirects': True,
        })

        return {
            'method': method,
            'url': url,
            'headers': headers,
            'params': params,
            'body': body_data,
            'body_type': body_type,
            'request_kwargs': request_kwargs,
            'resolved_variables': context.resolved_variables(),
        }

    def render_headers(self, headers, context):
        rendered = {}
        if isinstance(headers, list):
            for item in headers:
                if item.get('enabled', True) and item.get('key'):
                    rendered[item['key']] = self.resolve_value(str(item.get('value', '')), context)
            return rendered

        for key, value in (headers or {}).items():
            rendered[key] = self.resolve_value(str(value), context)
        return rendered

    def render_mapping(self, data, context):
        if isinstance(data, dict):
            return {key: self.render_mapping(value, context) for key, value in data.items()}
        if isinstance(data, list):
            return [self.render_mapping(item, context) for item in data]
        if isinstance(data, str):
            return self.resolve_value(data, context)
        return data

    def render_body(self, method, body, context):
        if not body or method not in ['POST', 'PUT', 'PATCH']:
            return 'none', None, {}

        body_type = body.get('type', 'none')
        content = body.get('data')
        request_kwargs = {}

        if body_type == 'json':
            rendered = self.render_mapping(content, context) if isinstance(content, (dict, list)) else content
            request_kwargs['json'] = rendered
            return body_type, rendered, request_kwargs

        if body_type == 'raw':
            rendered = self.resolve_value(content, context) if isinstance(content, str) else content
            request_kwargs['data'] = rendered
            return body_type, rendered, request_kwargs

        if body_type in ['form-data', 'x-www-form-urlencoded']:
            rendered = self.render_form_body(content, context)
            request_kwargs['data'] = rendered
            return body_type, rendered, request_kwargs

        rendered = self.render_mapping(content, context) if isinstance(content, (dict, list, str)) else content
        request_kwargs['json'] = rendered
        return body_type, rendered, request_kwargs

    def render_form_body(self, content, context):
        if isinstance(content, list):
            rendered = {}
            for item in content:
                if item.get('enabled', True) and item.get('key'):
                    rendered[item['key']] = self.resolve_value(str(item.get('value', '')), context)
            return rendered
        if isinstance(content, dict):
            return self.render_mapping(content, context)
        return content

    def resolve_value(self, value, context):
        if not isinstance(value, str):
            return value

        def replace_match(match):
            resolved = context.resolve_reference(match.group(1))
            if resolved is None:
                raise ValueError(f"Variable not found: {match.group(1)}")
            if isinstance(resolved, (dict, list)):
                return json.dumps(resolved, ensure_ascii=False)
            return str(resolved)

        replaced = self.variable_pattern.sub(replace_match, value)
        return self.resolver.resolve(replaced)

    def _resolve_relative_url(self, url, context):
        """当 URL 为相对路径时，自动拼接 env.variables.base_url。

        - 绝对 URL (http://... / https://...) 原样返回
        - 相对路径 (/api/... 或 api/...) 且 env 中存在 base_url 时拼接
        - base_url 支持 {{base_url}} 变量引用与 {value,type} 结构
        """
        if not url:
            return url
        # 已经是绝对 URL 则不处理
        if url.startswith(('http://', 'https://', '//')):
            return url

        base_url = context.env.get('base_url')
        if not base_url:
            return url

        # base_url 可能是 {value, type} 结构已被 _normalize_value 展开为纯字符串
        if isinstance(base_url, dict):
            base_url = base_url.get('value') or ''
        if not isinstance(base_url, str) or not base_url.strip():
            return url

        base_url = base_url.strip()
        # 确保 base_url 以 / 结尾，以便 urljoin 正确拼接
        if not base_url.endswith('/'):
            base_url += '/'
        return urljoin(base_url, url.lstrip('/'))

    def send_request(self, request_kwargs):
        # SSRF 防护（review P3-4）：API 测试允许访问内网目标（allow_private=True），
        # 但屏蔽云元数据端点（169.254.169.254 等），与全站出站策略对齐。
        target_url = request_kwargs.get('url')
        if target_url:
            validate_ssrf_url(target_url, allow_private=True)
        start_time = time.time()
        # 默认保持 TLS 证书校验（verify=True）。仅当调用方显式传入 verify=False
        # （即用户/环境显式配置“跳过证书校验”，例如自签名测试环境）时才关闭校验，
        # 杜绝“首次证书错误即静默降级为 verify=False”导致的中间人攻击（MITM）风险。
        if request_kwargs.get('verify') is False:
            response = requests.request(**request_kwargs)
        else:
            try:
                response = requests.request(**request_kwargs)
            except requests.exceptions.SSLError as ssl_err:
                logger.warning(
                    "TLS 证书校验失败且未启用“跳过证书校验”，按请求失败处理（不降级为 verify=False）: %s",
                    ssl_err,
                )
                raise
        response_time = (time.time() - start_time) * 1000
        return response, response_time

    def run_assertions(self, response, assertions, response_time):
        assertions = copy.deepcopy(assertions or [])
        for assertion in assertions:
            if assertion.get('type') == 'response_time':
                assertion['actual_time'] = response_time
        if not assertions:
            return []
        from .utils import execute_assertions
        return execute_assertions(response, assertions)

    def normalize_suite_assertions(self, assertions):
        normalized = []
        for assertion in assertions or []:
            item = copy.deepcopy(assertion)
            if item.get('type') == 'status_code' and 'expected' not in item and 'value' in item:
                item['expected'] = item.get('value')
            normalized.append(item)
        return normalized

    def run_extractors(self, response, response_payload, extractors):
        results = []
        variables = {}
        for extractor in extractors or []:
            if not extractor.get('enabled', True):
                continue

            result = {
                'name': extractor.get('name') or extractor.get('target') or 'extractor',
                'type': extractor.get('type'),
                'source': extractor.get('source'),
                'expression': extractor.get('expression'),
                'target': extractor.get('target'),
                'required': extractor.get('required', False),
                'success': False,
                'value': None,
                'error': '',
            }
            try:
                value = self.extract_value(response, response_payload, extractor)
                if value is None and extractor.get('default') is not None:
                    value = extractor.get('default')
                if value is None and extractor.get('required', False):
                    raise ValueError(f"Extractor returned empty value for {extractor.get('target')}")
                result['value'] = value
                result['success'] = value is not None or not extractor.get('required', False)
                if result['target'] and value is not None:
                    variables[result['target']] = value
            except Exception as exc:
                result['error'] = str(exc)
                result['success'] = False
            results.append(result)

        return results, variables

    def extract_value(self, response, response_payload, extractor):
        extractor_type = extractor.get('type')
        expression = extractor.get('expression')
        source = extractor.get('source')

        if extractor_type == 'header':
            return response.headers.get(expression)
        if extractor_type == 'status_code':
            return response.status_code
        if extractor_type == 'regex':
            text = response_payload.get('body') or ''
            match = re.search(expression or '', text)
            if not match:
                return None
            return match.group(1) if match.groups() else match.group(0)
        if extractor_type == 'json_path':
            payload = response_payload.get('json')
            if payload is None and source == 'body_text':
                payload = json.loads(response_payload.get('body') or '')
            if payload is None:
                raise ValueError('Response is not valid JSON')
            try:
                from jsonpath_ng import parse
            except ImportError as exc:
                raise ImportError('jsonpath-ng is required for json_path extractors') from exc
            matches = parse(expression or '').find(payload)
            return matches[0].value if matches else None
        raise ValueError(f"Unsupported extractor type: {extractor_type}")

    def build_response_payload(self, response):
        content_type = response.headers.get('content-type', '').lower()
        response_json = None
        if 'application/json' in content_type:
            try:
                response_json = response.json()
            except ValueError:
                response_json = None
        return {
            'headers': dict(response.headers),
            'body': response.text,
            'json': response_json,
        }

    def record_history(self, api_request, environment, executed_by, rendered, response_payload, response,
                       response_time, assertions_results, extracted_variables, extractor_results,
                       error_message=''):
        return RequestHistory.objects.create(
            request=api_request,
            environment=environment,
            request_data={
                'url': rendered['url'],
                'method': rendered['method'],
                'headers': rendered['headers'],
                'params': rendered['params'],
                'body': rendered['body'],
                'body_type': rendered.get('body_type', 'none'),
            },
            response_data=response_payload,
            status_code=response.status_code if response is not None else None,
            response_time=response_time,
            error_message=error_message,
            assertions_results=assertions_results,
            resolved_variables=rendered.get('resolved_variables', {}),
            extracted_variables=ExecutionContext().snapshot_scope(extracted_variables),
            extractor_results=extractor_results,
            executed_by=executed_by,
        )
