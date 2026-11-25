import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.urls import reverse
from requests import Response
from requests.structures import CaseInsensitiveDict

from apps.api_testing.execution_engine import ApiExecutionEngine
from apps.api_testing.importers.har import HarImporter
from apps.api_testing.importers.postman import PostmanImporter
from apps.api_testing.models import (
    ApiCollection,
    ApiRequest,
    Environment,
    RequestHistory,
    TestSuite,
    TestSuiteRequest,
)
from apps.projects.models import Project


User = get_user_model()


def build_response(status_code=200, body=None, headers=None):
    response = Response()
    response.status_code = status_code
    response._content = json.dumps(body or {}).encode('utf-8')
    response.headers = CaseInsensitiveDict(headers or {'content-type': 'application/json'})
    response.encoding = 'utf-8'
    response.url = 'https://example.test/mock'
    return response


class ApiExecutionEngineTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='secret123')
        self.project = Project.objects.create(category='api', 
            name='API Project',
            description='',
            project_type='HTTP',
            status='active',
            owner=self.user,
        )
        self.collection = ApiCollection.objects.create(
            name='Default Collection',
            project=self.project,
        )
        self.environment = Environment.objects.create(
            name='Local Env',
            scope='LOCAL',
            variables={
                'base_url': 'https://service.local',
            },
            project=self.project,
            created_by=self.user,
        )

    @patch('apps.api_testing.execution_engine.requests.request')
    def test_execute_suite_chains_extracted_runtime_variables(self, mock_request):
        login_request = ApiRequest.objects.create(
            collection=self.collection,
            name='Login',
            method='POST',
            url='{{base_url}}/login',
            body={'type': 'json', 'data': {'username': 'tester'}},
            created_by=self.user,
        )
        profile_request = ApiRequest.objects.create(
            collection=self.collection,
            name='Profile',
            method='GET',
            url='{{env.base_url}}/profile',
            headers=[
                {'key': 'Authorization', 'value': 'Bearer {{token}}', 'enabled': True},
            ],
            params={
                'token': '{{token}}',
                'runtime_token': '{{runtime.token}}',
            },
            created_by=self.user,
        )
        suite = TestSuite.objects.create(
            project=self.project,
            name='Chained Suite',
            environment=self.environment,
            created_by=self.user,
        )
        TestSuiteRequest.objects.create(
            test_suite=suite,
            request=login_request,
            order=1,
            extractors=[
                {
                    'name': 'token',
                    'enabled': True,
                    'source': 'body_json',
                    'type': 'json_path',
                    'expression': '$.data.token',
                    'target': 'token',
                    'required': True,
                }
            ],
        )
        TestSuiteRequest.objects.create(
            test_suite=suite,
            request=profile_request,
            order=2,
        )

        mock_request.side_effect = [
            build_response(body={'data': {'token': 'abc123'}}),
            build_response(body={'ok': True}),
        ]

        result = ApiExecutionEngine().execute_test_suite(suite, executed_by=self.user)

        self.assertTrue(result['success'])
        self.assertEqual(result['passed_count'], 2)
        self.assertEqual(mock_request.call_count, 2)

        second_call = mock_request.call_args_list[1].kwargs
        self.assertEqual(second_call['url'], 'https://service.local/profile')
        self.assertEqual(second_call['headers']['Authorization'], 'Bearer abc123')
        self.assertEqual(second_call['params']['token'], 'abc123')
        self.assertEqual(second_call['params']['runtime_token'], 'abc123')

        execution = result['execution']
        self.assertEqual(execution.context_snapshot['runtime']['token'], '***')

        histories = RequestHistory.objects.order_by('id')
        self.assertEqual(histories.count(), 2)
        self.assertEqual(histories[0].extracted_variables['token'], '***')
        self.assertEqual(histories[1].request_data['headers']['Authorization'], 'Bearer abc123')

    @patch('apps.api_testing.execution_engine.requests.request')
    def test_required_extractor_failure_stops_suite(self, mock_request):
        first_request = ApiRequest.objects.create(
            collection=self.collection,
            name='Step One',
            method='GET',
            url='{{base_url}}/one',
            created_by=self.user,
        )
        second_request = ApiRequest.objects.create(
            collection=self.collection,
            name='Step Two',
            method='GET',
            url='{{base_url}}/two',
            created_by=self.user,
        )
        suite = TestSuite.objects.create(
            project=self.project,
            name='Failure Suite',
            environment=self.environment,
            created_by=self.user,
            continue_on_failure=False,
        )
        TestSuiteRequest.objects.create(
            test_suite=suite,
            request=first_request,
            order=1,
            extractors=[
                {
                    'name': 'missing_token',
                    'enabled': True,
                    'source': 'body_json',
                    'type': 'json_path',
                    'expression': '$.data.token',
                    'target': 'token',
                    'required': True,
                }
            ],
        )
        TestSuiteRequest.objects.create(
            test_suite=suite,
            request=second_request,
            order=2,
        )

        mock_request.return_value = build_response(body={'data': {}})

        result = ApiExecutionEngine().execute_test_suite(suite, executed_by=self.user)

        self.assertFalse(result['success'])
        self.assertEqual(result['failed_count'], 1)
        self.assertEqual(result['passed_count'], 0)
        self.assertEqual(mock_request.call_count, 1)
        self.assertEqual(len(result['results']), 1)
        self.assertIn('Extractor', result['results'][0]['error'])


POSTMAN_COLLECTION = {
    "info": {
        "name": "Demo Collection",
        "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
    },
    "item": [
        {
            "name": "Get User",
            "request": {
                "method": "GET",
                "url": {
                    "protocol": "https",
                    "host": ["api", "example", "com"],
                    "path": ["users", "{{user_id}}"],
                    "query": [{"key": "active", "value": "true"}],
                },
                "header": [{"key": "Authorization", "value": "Bearer token"}],
                "description": "获取用户信息",
            },
            "response": [{"code": 200, "status": "OK"}],
        },
        {
            "name": "Create User",
            "request": {
                "method": "POST",
                "url": "https://api.example.com/users",
                "header": [{"key": "Content-Type", "value": "application/json"}],
                "body": {
                    "mode": "raw",
                    "raw": '{"name": "test"}',
                },
            },
            "event": [
                {
                    "listen": "test",
                    "script": {"exec": ["pm.test('status', () => {", "pm.response.to.have.status(200);", "});"]},
                }
            ],
        },
        {
            "name": "Folder",
            "item": [
                {
                    "name": "Nested Request",
                    "request": {
                        "method": "DELETE",
                        "url": "https://api.example.com/users/1",
                    },
                }
            ],
        },
    ],
}

HAR_DATA = {
    "log": {
        "entries": [
            {
                "request": {
                    "method": "GET",
                    "url": "https://api.example.com/items?q=hello",
                    "headers": [{"name": "Accept", "value": "application/json"}],
                    "queryString": [{"name": "q", "value": "hello"}],
                },
                "response": {"status": 200, "statusText": "OK"},
            },
            {
                "request": {
                    "method": "POST",
                    "url": "https://other.example.com/webhook",
                    "headers": [],
                    "postData": {
                        "mimeType": "application/json",
                        "text": '{"event": "test"}',
                    },
                },
                "response": {"status": 204, "statusText": "No Content"},
            },
            {
                "request": {
                    "method": "GET",
                    "url": "",
                    "headers": [],
                },
            },
        ]
    }
}


class ImporterTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='importer', password='secret123')
        self.project = Project.objects.create(category='api', 
            name='Import Project',
            description='',
            project_type='HTTP',
            status='active',
            owner=self.user,
        )
        self.collection = ApiCollection.objects.create(
            name='Import Collection',
            project=self.project,
        )

    def test_postman_importer_parses_url_and_body(self):
        importer = PostmanImporter(
            project=self.project,
            collection=self.collection,
            created_by=self.user,
        )
        items = importer.parse(POSTMAN_COLLECTION)
        self.assertEqual(len(items), 3)

        get_user = items[0]
        self.assertEqual(get_user.name, "Get User")
        self.assertEqual(get_user.method, "GET")
        self.assertEqual(get_user.url, "https://api.example.com/users/{{user_id}}")
        self.assertEqual(get_user.params, {"active": "true"})
        self.assertEqual(get_user.headers, {"Authorization": "Bearer token"})
        self.assertEqual(get_user.assertions[0]["type"], "status_code")
        self.assertEqual(get_user.assertions[0]["expected"], 200)

        create_user = items[1]
        self.assertEqual(create_user.name, "Create User")
        self.assertEqual(create_user.method, "POST")
        self.assertEqual(create_user.body["type"], "json")
        self.assertEqual(create_user.body["data"], '{"name": "test"}')
        self.assertEqual(create_user.assertions[0]["type"], "postman_test")

        nested = items[2]
        self.assertEqual(nested.name, "Nested Request")
        self.assertEqual(nested.method, "DELETE")

    def test_postman_importer_import_data(self):
        importer = PostmanImporter(
            project=self.project,
            collection=self.collection,
            created_by=self.user,
        )
        result = importer.import_data(POSTMAN_COLLECTION)
        self.assertEqual(result.total, 3)
        self.assertEqual(result.created, 3)
        self.assertEqual(result.skipped, 0)
        self.assertEqual(ApiRequest.objects.filter(collection=self.collection).count(), 3)

    def test_postman_skip_existing(self):
        ApiRequest.objects.create(
            collection=self.collection,
            name="Existing",
            method="GET",
            url="https://api.example.com/users/{{user_id}}",
            created_by=self.user,
        )
        importer = PostmanImporter(
            project=self.project,
            collection=self.collection,
            created_by=self.user,
            import_mode="skip_existing",
        )
        result = importer.import_data(POSTMAN_COLLECTION)
        self.assertEqual(result.total, 3)
        self.assertEqual(result.created, 2)
        self.assertEqual(result.skipped, 1)

    def test_har_importer_parses_and_filters(self):
        importer = HarImporter(
            project=self.project,
            collection=self.collection,
            created_by=self.user,
            options={"filter_domain": "api.example.com"},
        )
        items = importer.parse(HAR_DATA)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.method, "GET")
        self.assertEqual(item.url, "https://api.example.com/items?q=hello")
        self.assertEqual(item.params, {"q": "hello"})
        self.assertEqual(item.headers, {"Accept": "application/json"})
        self.assertEqual(item.assertions[0]["expected"], 200)

    def test_har_import_data(self):
        importer = HarImporter(
            project=self.project,
            collection=self.collection,
            created_by=self.user,
        )
        result = importer.import_data(HAR_DATA)
        self.assertEqual(result.total, 2)
        self.assertEqual(result.created, 2)
        self.assertEqual(ApiRequest.objects.filter(collection=self.collection).count(), 2)


class ImportBatchApiTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='api_importer', password='secret123')
        self.client = Client()
        self.client.force_login(self.user)
        self.project = Project.objects.create(category='api', 
            name='API Import Project',
            project_type='HTTP',
            status='active',
            owner=self.user,
        )
        self.url = reverse('apirequest-import-batch')

    def test_import_batch_postman(self):
        response = self.client.post(
            self.url,
            data=json.dumps({
                "project_id": self.project.id,
                "import_type": "postman",
                "import_mode": "add",
                "data": POSTMAN_COLLECTION,
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["import_type"], "postman")
        self.assertEqual(data["statistics"]["total"], 3)
        self.assertEqual(data["statistics"]["created"], 3)

        collection = ApiCollection.objects.get(project=self.project, name="Demo Collection")
        self.assertEqual(collection.requests.count(), 3)

    def test_import_batch_har(self):
        response = self.client.post(
            self.url,
            data=json.dumps({
                "project_id": self.project.id,
                "import_type": "har",
                "import_mode": "add",
                "data": HAR_DATA,
                "options": {"filter_domain": "api.example.com"},
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["statistics"]["total"], 1)
        self.assertEqual(data["statistics"]["created"], 1)

    def test_import_batch_swagger_compatible(self):
        response = self.client.post(
            self.url,
            data=json.dumps({
                "project_id": self.project.id,
                "import_type": "swagger",
                "import_mode": "skip_existing",
                "requests": [
                    {
                        "name": "Swagger Get",
                        "method": "GET",
                        "url": "https://api.example.com/swagger",
                        "headers": {"X-Api": "1"},
                    },
                    {
                        "name": "Swagger Get",
                        "method": "GET",
                        "url": "https://api.example.com/swagger",
                    },
                ],
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["statistics"]["total"], 2)
        self.assertEqual(data["statistics"]["created"], 1)
        self.assertEqual(data["statistics"]["skipped"], 1)

    def test_import_batch_unsupported_type(self):
        response = self.client.post(
            self.url,
            data=json.dumps({
                "project_id": self.project.id,
                "import_type": "insomnia",
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("不支持的导入类型", response.json()["error"])

    def test_import_batch_missing_data(self):
        response = self.client.post(
            self.url,
            data=json.dumps({
                "project_id": self.project.id,
                "import_type": "postman",
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("data", response.json()["error"])


class VariableCryptoTestCase(TestCase):
    def test_encrypt_decrypt_symmetric(self):
        from apps.api_testing.crypto import VariableCrypto

        crypto = VariableCrypto()
        original = "sk-123456"
        encrypted = crypto.encrypt(original)
        self.assertNotEqual(encrypted, original)
        self.assertEqual(crypto.decrypt(encrypted), original)

    def test_decrypt_invalid_value_returns_original(self):
        from apps.api_testing.crypto import VariableCrypto

        crypto = VariableCrypto()
        self.assertEqual(crypto.decrypt("not-a-token"), "not-a-token")


class EnvironmentVariableTypeTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='env_tester', password='secret123')
        self.project = Project.objects.create(category='api', 
            name='Env Project',
            project_type='HTTP',
            status='active',
            owner=self.user,
        )

    def test_serializer_masks_secret_variables(self):
        from apps.api_testing.serializers import EnvironmentSerializer

        env = Environment.objects.create(
            name='Secret Env',
            scope='LOCAL',
            project=self.project,
            created_by=self.user,
            variables={
                'api_key': {'value': 'plain-secret', 'type': 'secret'},
                'base_url': {'value': 'https://api.example.com', 'type': 'string'},
            },
        )
        serializer = EnvironmentSerializer(env)
        variables = serializer.data['variables']
        self.assertEqual(variables['api_key'], {'value': '********', 'type': 'secret'})
        self.assertEqual(variables['base_url'], {'value': 'https://api.example.com', 'type': 'string'})

    def test_serializer_encrypts_secret_on_create(self):
        from apps.api_testing.crypto import VariableCrypto
        from apps.api_testing.serializers import EnvironmentSerializer

        serializer = EnvironmentSerializer(
            data={
                'name': 'Create Secret Env',
                'scope': 'LOCAL',
                'project': self.project.id,
                'variables': {
                    'api_key': {'value': 'super-secret', 'type': 'secret'},
                },
            },
            context={'request': type('R', (), {'user': self.user})()},
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        env = serializer.save()
        env.refresh_from_db()
        raw_value = env.variables['api_key']['value']
        self.assertNotEqual(raw_value, 'super-secret')
        self.assertEqual(VariableCrypto().decrypt(raw_value), 'super-secret')

    def test_serializer_preserves_secret_when_masked(self):
        from apps.api_testing.crypto import VariableCrypto

        env = Environment.objects.create(
            name='Update Secret Env',
            scope='LOCAL',
            project=self.project,
            created_by=self.user,
            variables={
                'api_key': {'value': 'old-secret', 'type': 'secret'},
            },
        )
        # 模拟前端以 ******** 提交表示不修改 secret
        from apps.api_testing.serializers import EnvironmentSerializer

        serializer = EnvironmentSerializer(
            instance=env,
            data={
                'name': 'Update Secret Env',
                'scope': 'LOCAL',
                'project': self.project.id,
                'variables': {
                    'api_key': {'value': '********', 'type': 'secret'},
                },
            },
            partial=True,
            context={'request': type('R', (), {'user': self.user})()},
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        updated = serializer.save()
        updated.refresh_from_db()
        self.assertEqual(VariableCrypto().decrypt(updated.variables['api_key']['value']), 'old-secret')

    def test_execution_context_decrypts_secret_variables(self):
        from apps.api_testing.crypto import VariableCrypto
        from apps.api_testing.execution_engine import ExecutionContext

        encrypted = VariableCrypto().encrypt('real-api-key')
        context = ExecutionContext(env={
            'api_key': {'value': encrypted, 'type': 'secret'},
            'base_url': {'value': 'https://api.example.com', 'type': 'string'},
        })
        self.assertEqual(context.resolve_reference('env.api_key'), 'real-api-key')
        self.assertEqual(context.resolve_reference('env.base_url'), 'https://api.example.com')

    def test_execution_context_compatible_with_legacy_string_variables(self):
        from apps.api_testing.execution_engine import ExecutionContext

        context = ExecutionContext(env={
            'base_url': 'https://legacy.example.com',
        })
        self.assertEqual(context.resolve_reference('env.base_url'), 'https://legacy.example.com')


class EnvironmentHealthCheckTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='health_tester', password='secret123')
        self.client = Client()
        self.client.force_login(self.user)
        self.project = Project.objects.create(category='api', 
            name='Health Project',
            project_type='HTTP',
            status='active',
            owner=self.user,
        )

    @patch('apps.api_testing.views.requests.get')
    def test_health_check_success(self, mock_get):
        from django.http import HttpResponse

        env = Environment.objects.create(
            name='Healthy Env',
            scope='LOCAL',
            project=self.project,
            created_by=self.user,
            health_check_url='https://api.example.com/health',
        )
        mock_response = HttpResponse(status=200)
        mock_response.status_code = 200
        mock_get.return_value = mock_response

        response = self.client.post(f'/api/api-testing/environments/{env.id}/health_check/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['healthy'])
        self.assertEqual(data['status_code'], 200)
        env.refresh_from_db()
        self.assertTrue(env.is_healthy)
        self.assertIsNotNone(env.last_health_check)

    @patch('apps.api_testing.views.requests.get')
    def test_health_check_failure_503(self, mock_get):
        from django.http import HttpResponse

        env = Environment.objects.create(
            name='Unhealthy Env',
            scope='LOCAL',
            project=self.project,
            created_by=self.user,
            health_check_url='https://api.example.com/health',
        )
        mock_response = HttpResponse(status=503)
        mock_response.status_code = 503
        mock_get.return_value = mock_response

        response = self.client.post(f'/api/api-testing/environments/{env.id}/health_check/')
        self.assertEqual(response.status_code, 503)
        data = response.json()
        self.assertFalse(data['healthy'])
        self.assertEqual(data['status_code'], 503)

    def test_health_check_missing_url(self):
        env = Environment.objects.create(
            name='No Check Env',
            scope='LOCAL',
            project=self.project,
            created_by=self.user,
        )
        response = self.client.post(f'/api/api-testing/environments/{env.id}/health_check/')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['healthy'])

    @patch('apps.api_testing.views.requests.get')
    def test_health_check_unsafe_scheme_rejected(self, mock_get):
        """SSRF 防护：危险协议（file:// / gopher:// 等）直接 400，不发起任何请求。"""
        env = Environment.objects.create(
            name='Unsafe Scheme Env',
            scope='LOCAL',
            project=self.project,
            created_by=self.user,
            health_check_url='file:///etc/passwd',
        )
        response = self.client.post(f'/api/api-testing/environments/{env.id}/health_check/')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['healthy'])
        mock_get.assert_not_called()

    def test_environment_sort_order_default(self):
        env = Environment.objects.create(
            name='Sorted Env',
            scope='GLOBAL',
            created_by=self.user,
        )
        self.assertEqual(env.sort_order, 0)

    @patch('apps.api_testing.views.requests.get')
    def test_health_check_timeout(self, mock_get):
        """健康检查超时 → is_healthy=False"""
        import requests as req_lib
        env = Environment.objects.create(
            name='Timeout Env',
            scope='LOCAL',
            project=self.project,
            created_by=self.user,
            health_check_url='https://slow.example.com/health',
        )
        mock_get.side_effect = req_lib.Timeout('Connection timed out')

        response = self.client.post(f'/api/api-testing/environments/{env.id}/health_check/')
        self.assertEqual(response.status_code, 503)
        data = response.json()
        self.assertFalse(data['healthy'])
        self.assertIn('error', data)
        env.refresh_from_db()
        self.assertFalse(env.is_healthy)
        self.assertIsNotNone(env.last_health_check)

    @patch('apps.api_testing.views.requests.get')
    def test_health_check_uses_base_url_fallback(self, mock_get):
        """未配置 health_check_url 时，fallback 到 variables.base_url"""
        from django.http import HttpResponse
        env = Environment.objects.create(
            name='Fallback Env',
            scope='LOCAL',
            project=self.project,
            created_by=self.user,
            variables={'base_url': 'https://fallback.example.com'},
        )
        mock_response = HttpResponse(status=200)
        mock_response.status_code = 200
        mock_get.return_value = mock_response

        response = self.client.post(f'/api/api-testing/environments/{env.id}/health_check/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['healthy'])
        # 验证 requests.get 被调用时使用了 base_url（默认校验 TLS 证书，review P2-6）
        mock_get.assert_called_once_with(
            'https://fallback.example.com', timeout=10, verify=True
        )

    @patch('apps.api_testing.views.requests.get')
    def test_health_check_connection_error(self, mock_get):
        """健康检查连接错误 → is_healthy=False"""
        import requests as req_lib
        env = Environment.objects.create(
            name='ConnErr Env',
            scope='LOCAL',
            project=self.project,
            created_by=self.user,
            health_check_url='https://unreachable.example.com/health',
        )
        mock_get.side_effect = req_lib.ConnectionError('DNS resolution failed')

        response = self.client.post(f'/api/api-testing/environments/{env.id}/health_check/')
        self.assertEqual(response.status_code, 503)
        data = response.json()
        self.assertFalse(data['healthy'])
        self.assertIn('error', data)

    @patch('apps.api_testing.views.requests.get')
    def test_batch_health_check_mixed(self, mock_get):
        """批量健康检查：多个环境混合结果"""
        from django.http import HttpResponse

        env1 = Environment.objects.create(
            name='Batch Healthy', scope='LOCAL', project=self.project,
            created_by=self.user, health_check_url='https://api1.example.com/health',
        )
        env2 = Environment.objects.create(
            name='Batch Unhealthy', scope='LOCAL', project=self.project,
            created_by=self.user, health_check_url='https://api2.example.com/health',
        )
        env3 = Environment.objects.create(
            name='Batch No URL', scope='LOCAL', project=self.project,
            created_by=self.user,
        )

        def side_effect(url, **kwargs):
            if 'api1' in url:
                resp = HttpResponse(status=200)
                resp.status_code = 200
                return resp
            resp = HttpResponse(status=500)
            resp.status_code = 500
            return resp

        mock_get.side_effect = side_effect

        response = self.client.post('/api/api-testing/environments/batch_health_check/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['total'], 3)
        self.assertEqual(data['healthy'], 1)
        self.assertEqual(data['unhealthy'], 2)

        # 验证结果列表
        names = {r['name']: r for r in data['results']}
        self.assertTrue(names['Batch Healthy']['healthy'])
        self.assertFalse(names['Batch Unhealthy']['healthy'])
        self.assertFalse(names['Batch No URL']['healthy'])

    @patch('apps.api_testing.views.requests.get')
    def test_batch_health_check_by_project(self, mock_get):
        """批量健康检查按 project_id 过滤"""
        from django.http import HttpResponse

        other_project = Project.objects.create(category='api', 
            name='Other Project', project_type='HTTP', status='active', owner=self.user,
        )
        Environment.objects.create(
            name='In Project', scope='LOCAL', project=self.project,
            created_by=self.user, health_check_url='https://in.example.com/health',
        )
        Environment.objects.create(
            name='Other Project Env', scope='LOCAL', project=other_project,
            created_by=self.user, health_check_url='https://out.example.com/health',
        )

        mock_response = HttpResponse(status=200)
        mock_response.status_code = 200
        mock_get.return_value = mock_response

        response = self.client.post(
            '/api/api-testing/environments/batch_health_check/',
            data=json.dumps({'project_id': self.project.id}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['results'][0]['name'], 'In Project')


class ExecutionContextFromEnvironmentTestCase(TestCase):
    """测试 ExecutionContext.from_environment 变量解析"""

    def setUp(self):
        self.user = User.objects.create_user(username='ctx_tester', password='secret123')
        self.project = Project.objects.create(category='api', 
            name='Ctx Project', project_type='HTTP', status='active', owner=self.user,
        )

    def test_from_environment_resolves_variables(self):
        """from_environment 正确加载 variables 到 env scope"""
        from apps.api_testing.execution_engine import ExecutionContext

        env = Environment.objects.create(
            name='Ctx Env', scope='LOCAL', project=self.project,
            created_by=self.user,
            variables={'base_url': 'https://api.example.com', 'token': 'abc123'},
        )
        ctx = ExecutionContext.from_environment(env)
        self.assertEqual(ctx.resolve_reference('base_url'), 'https://api.example.com')
        self.assertEqual(ctx.resolve_reference('token'), 'abc123')
        self.assertEqual(ctx.resolve_reference('env.base_url'), 'https://api.example.com')

    def test_from_environment_empty(self):
        """空环境变量的环境不报错"""
        from apps.api_testing.execution_engine import ExecutionContext

        env = Environment.objects.create(
            name='Empty Env', scope='LOCAL', project=self.project,
            created_by=self.user,
        )
        ctx = ExecutionContext.from_environment(env)
        self.assertIsNone(ctx.resolve_reference('base_url'))

    def test_from_environment_none(self):
        """传入 None 不报错"""
        from apps.api_testing.execution_engine import ExecutionContext

        ctx = ExecutionContext.from_environment(None)
        self.assertIsNone(ctx.resolve_reference('base_url'))
        self.assertTrue(ctx.verify_ssl, '无环境时默认必须校验 TLS')

    def test_from_environment_reads_verify_ssl(self):
        """环境级 verify_ssl 开关必须传到 context（自签名环境可关闭校验）。"""
        from apps.api_testing.execution_engine import ExecutionContext

        env = Environment.objects.create(
            name='Self Signed Env', scope='LOCAL', project=self.project,
            created_by=self.user, verify_ssl=False,
        )
        ctx = ExecutionContext.from_environment(env)
        self.assertFalse(ctx.verify_ssl)

    def test_from_environment_verify_ssl_defaults_true(self):
        """Environment 默认 verify_ssl=True（安全默认）。"""
        from apps.api_testing.execution_engine import ExecutionContext

        env = Environment.objects.create(
            name='Default Env', scope='LOCAL', project=self.project,
            created_by=self.user,
        )
        ctx = ExecutionContext.from_environment(env)
        self.assertTrue(ctx.verify_ssl)
        self.assertTrue(env.verify_ssl)


class RelativeUrlResolutionTestCase(TestCase):
    """测试相对 URL 自动拼接 base_url"""

    def setUp(self):
        self.user = User.objects.create_user(username='url_tester', password='secret123')
        self.project = Project.objects.create(category='api', 
            name='URL Project', project_type='HTTP', status='active', owner=self.user,
        )
        self.collection = ApiCollection.objects.create(
            name='URL Collection', project=self.project,
        )

    def _make_request(self, url, env_variables=None):
        from apps.api_testing.execution_engine import ExecutionContext

        env = Environment.objects.create(
            name='URL Env', scope='LOCAL', project=self.project,
            created_by=self.user,
            variables=env_variables or {},
        )
        api_request = ApiRequest.objects.create(
            collection=self.collection, name='Test', method='GET',
            url=url, created_by=self.user,
        )
        ctx = ExecutionContext.from_environment(env)
        engine = ApiExecutionEngine()
        rendered = engine.render_request(api_request, ctx)
        return rendered['url']

    def test_relative_url_prefixed_with_base_url(self):
        """相对路径 /api/users 拼接 base_url"""
        url = self._make_request(
            '/api/users',
            env_variables={'base_url': 'https://api.example.com'},
        )
        self.assertEqual(url, 'https://api.example.com/api/users')

    def test_relative_url_no_leading_slash(self):
        """相对路径 api/users (无前导 /) 也正确拼接"""
        url = self._make_request(
            'api/users',
            env_variables={'base_url': 'https://api.example.com'},
        )
        self.assertEqual(url, 'https://api.example.com/api/users')

    def test_absolute_url_not_modified(self):
        """绝对 URL 不被修改"""
        url = self._make_request(
            'https://other.example.com/api/users',
            env_variables={'base_url': 'https://api.example.com'},
        )
        self.assertEqual(url, 'https://other.example.com/api/users')

    def test_relative_url_no_base_url(self):
        """无 base_url 时相对路径原样返回"""
        url = self._make_request('/api/users', env_variables={})
        self.assertEqual(url, '/api/users')

    def test_base_url_with_trailing_slash(self):
        """base_url 带尾部 / 时拼接正确"""
        url = self._make_request(
            '/api/users',
            env_variables={'base_url': 'https://api.example.com/'},
        )
        self.assertEqual(url, 'https://api.example.com/api/users')

    def test_base_url_variable_reference_in_url(self):
        """URL 中使用 {{base_url}} 变量引用时正常解析（且不会被二次拼接）"""
        url = self._make_request(
            '{{base_url}}/api/users',
            env_variables={'base_url': 'https://api.example.com'},
        )
        # resolve_value 将 {{base_url}} 替换为 https://api.example.com/api/users
        # 这是绝对 URL，_resolve_relative_url 不会再拼接
        self.assertEqual(url, 'https://api.example.com/api/users')

    def test_protocol_relative_url_not_prefixed(self):
        """协议相对 URL //api.example.com/path 不被拼接"""
        url = self._make_request(
            '//api.example.com/api/users',
            env_variables={'base_url': 'https://other.example.com'},
        )
        self.assertEqual(url, '//api.example.com/api/users')

    def test_http_url_not_prefixed(self):
        """http URL 不被拼接"""
        url = self._make_request(
            'http://api.example.com/api/users',
            env_variables={'base_url': 'https://other.example.com'},
        )
        self.assertEqual(url, 'http://api.example.com/api/users')

    def test_https_url_not_prefixed(self):
        """https URL 不被拼接"""
        url = self._make_request(
            'https://api.example.com/api/users',
            env_variables={'base_url': 'https://other.example.com'},
        )
        self.assertEqual(url, 'https://api.example.com/api/users')


class VerifySslPropagationTestCase(TestCase):
    """环境 verify_ssl 开关必须从 Environment → Context → request_kwargs 贯通。

    2026-11-20：render_request 曾硬编码 verify=True，导致自签名/IP 证书环境
    （如 https://192.168.2.68:6088）必然 CERTIFICATE_VERIFY_FAILED。
    """

    def setUp(self):
        self.user = User.objects.create_user(username='ssl_tester', password='secret123')
        self.project = Project.objects.create(
            category='api', name='SSL Project', project_type='HTTP',
            status='active', owner=self.user,
        )
        self.collection = ApiCollection.objects.create(
            name='SSL Collection', project=self.project,
        )
        self.request = ApiRequest.objects.create(
            collection=self.collection, name='SSL Test', method='GET',
            url='https://192.168.2.68:6088/prod-api/auth/code', created_by=self.user,
        )

    def _render_verify(self, env_verify_ssl):
        from apps.api_testing.execution_engine import ApiExecutionEngine, ExecutionContext

        env = Environment.objects.create(
            name='SSL Env', scope='LOCAL', project=self.project,
            created_by=self.user, verify_ssl=env_verify_ssl,
        )
        ctx = ExecutionContext.from_environment(env)
        rendered = ApiExecutionEngine().render_request(self.request, ctx)
        return rendered['request_kwargs']['verify']

    def test_verify_true_by_default(self):
        self.assertIs(self._render_verify(True), True,
                      '默认环境必须校验 TLS 证书')

    def test_verify_false_propagates_to_request_kwargs(self):
        self.assertIs(self._render_verify(False), False,
                      '关闭校验的环境必须把 verify=False 传到 requests')

    def test_serializer_exposes_verify_ssl(self):
        from apps.api_testing.serializers import EnvironmentSerializer

        env = Environment.objects.create(
            name='SSL Serializer Env', scope='LOCAL', project=self.project,
            created_by=self.user, verify_ssl=False,
        )
        data = EnvironmentSerializer(env).data
        self.assertIn('verify_ssl', data)
        self.assertIs(data['verify_ssl'], False)


class EnvironmentFilterTestCase(TestCase):
    """测试 is_healthy 过滤"""

    def setUp(self):
        self.user = User.objects.create_user(username='filter_tester', password='secret123')
        self.client = Client()
        self.client.force_login(self.user)
        self.project = Project.objects.create(category='api', 
            name='Filter Project', project_type='HTTP', status='active', owner=self.user,
        )
        self.healthy_env = Environment.objects.create(
            name='Healthy', scope='LOCAL', project=self.project,
            created_by=self.user, is_healthy=True,
        )
        self.unhealthy_env = Environment.objects.create(
            name='Unhealthy', scope='LOCAL', project=self.project,
            created_by=self.user, is_healthy=False,
        )
        self.unknown_env = Environment.objects.create(
            name='Unknown', scope='LOCAL', project=self.project,
            created_by=self.user, is_healthy=None,
        )

    def test_filter_is_healthy_true(self):
        response = self.client.get('/api/api-testing/environments/?is_healthy=true')
        self.assertEqual(response.status_code, 200)
        names = [e['name'] for e in response.json()['results']]
        self.assertIn('Healthy', names)
        self.assertNotIn('Unhealthy', names)

    def test_filter_is_healthy_false(self):
        response = self.client.get('/api/api-testing/environments/?is_healthy=false')
        self.assertEqual(response.status_code, 200)
        names = [e['name'] for e in response.json()['results']]
        self.assertIn('Unhealthy', names)
        self.assertNotIn('Healthy', names)


# ============================================================
# T8: JSON Schema 校验（契约测试）
# ============================================================

class SchemaValidatorTestCase(TestCase):
    """schema_validator 模块测试"""

    def test_validate_pass_valid_instance(self):
        """合法实例通过校验"""
        from apps.api_testing.schema_validator import validate_response
        schema = {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "name": {"type": "string"},
            },
            "required": ["id", "name"],
        }
        instance = {"id": 1, "name": "test"}
        result = validate_response(instance, schema)
        self.assertTrue(result.passed)
        self.assertEqual(result.errors, [])

    def test_validate_fail_missing_required(self):
        """缺少必填字段 → 失败"""
        from apps.api_testing.schema_validator import validate_response
        schema = {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "name": {"type": "string"},
            },
            "required": ["id", "name"],
        }
        instance = {"id": 1}
        result = validate_response(instance, schema)
        self.assertFalse(result.passed)
        self.assertEqual(len(result.errors), 1)
        self.assertIn("name", result.errors[0]["message"])

    def test_validate_fail_wrong_type(self):
        """类型不匹配 → 失败"""
        from apps.api_testing.schema_validator import validate_response
        schema = {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
            },
            "required": ["id"],
        }
        instance = {"id": "not-a-number"}
        result = validate_response(instance, schema)
        self.assertFalse(result.passed)
        self.assertIn("integer", result.errors[0]["message"])

    def test_validate_fail_enum_constraint(self):
        """枚举校验失败"""
        from apps.api_testing.schema_validator import validate_response
        schema = {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["active", "inactive"]},
            },
            "required": ["status"],
        }
        instance = {"status": "deleted"}
        result = validate_response(instance, schema)
        self.assertFalse(result.passed)
        self.assertEqual(result.errors[0]["validator"], "enum")

    def test_validate_multiple_errors(self):
        """多个校验错误"""
        from apps.api_testing.schema_validator import validate_response
        schema = {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "name": {"type": "string"},
                "age": {"type": "integer", "minimum": 0},
            },
            "required": ["id", "name", "age"],
        }
        instance = {"id": "bad", "age": -1}
        result = validate_response(instance, schema)
        self.assertFalse(result.passed)
        self.assertGreaterEqual(len(result.errors), 2)

    def test_validate_empty_schema(self):
        """空 schema → 失败"""
        from apps.api_testing.schema_validator import validate_response
        result = validate_response({"a": 1}, {})
        self.assertFalse(result.passed)
        self.assertIn("Schema", result.errors[0]["message"])

    def test_validate_invalid_schema(self):
        """schema 本身不合法"""
        from apps.api_testing.schema_validator import validate_response
        result = validate_response({"a": 1}, {"type": "invalid_type"})
        self.assertFalse(result.passed)
        self.assertIn("不合法", result.errors[0]["message"])

    def test_validate_nested_object(self):
        """嵌套对象校验"""
        from apps.api_testing.schema_validator import validate_response
        schema = {
            "type": "object",
            "properties": {
                "user": {
                    "type": "object",
                    "properties": {
                        "email": {"type": "string", "format": "email"},
                    },
                    "required": ["email"],
                },
            },
            "required": ["user"],
        }
        # 合法
        result = validate_response({"user": {"email": "test@example.com"}}, schema)
        self.assertTrue(result.passed)
        # 非法：缺 email
        result = validate_response({"user": {}}, schema)
        self.assertFalse(result.passed)

    def test_validate_array_items(self):
        """数组元素校验"""
        from apps.api_testing.schema_validator import validate_response
        schema = {
            "type": "array",
            "items": {"type": "integer"},
        }
        result = validate_response([1, 2, 3], schema)
        self.assertTrue(result.passed)
        result = validate_response([1, "two", 3], schema)
        self.assertFalse(result.passed)

    def test_first_error_path(self):
        """first_error_path 正确返回路径"""
        from apps.api_testing.schema_validator import validate_response
        schema = {
            "type": "object",
            "properties": {
                "nested": {
                    "type": "object",
                    "properties": {
                        "value": {"type": "integer"},
                    },
                    "required": ["value"],
                },
            },
            "required": ["nested"],
        }
        instance = {"nested": {"value": "bad"}}
        result = validate_response(instance, schema)
        self.assertFalse(result.passed)
        self.assertIn("value", result.first_error_path)

    def test_infer_schema_from_example_dict(self):
        """从示例推断 schema"""
        from apps.api_testing.schema_validator import infer_schema_from_example
        example = {"id": 1, "name": "test", "active": True, "tags": ["a"]}
        schema = infer_schema_from_example(example)
        self.assertEqual(schema["type"], "object")
        self.assertIn("id", schema["properties"])
        self.assertEqual(schema["properties"]["id"]["type"], "integer")
        self.assertEqual(schema["properties"]["name"]["type"], "string")
        self.assertEqual(schema["properties"]["active"]["type"], "boolean")
        self.assertEqual(schema["properties"]["tags"]["type"], "array")
        self.assertIn("id", schema["required"])

    def test_infer_schema_from_example_nested(self):
        """嵌套示例推断"""
        from apps.api_testing.schema_validator import infer_schema_from_example
        example = {"user": {"name": "Alice", "age": 30}}
        schema = infer_schema_from_example(example)
        self.assertEqual(schema["type"], "object")
        user_schema = schema["properties"]["user"]
        self.assertEqual(user_schema["type"], "object")
        self.assertEqual(user_schema["properties"]["name"]["type"], "string")
        self.assertEqual(user_schema["properties"]["age"]["type"], "integer")

    def test_infer_schema_empty_list(self):
        """空列表推断"""
        from apps.api_testing.schema_validator import infer_schema_from_example
        schema = infer_schema_from_example([])
        self.assertEqual(schema["type"], "array")

    def test_infer_schema_none(self):
        """None 推断为 null"""
        from apps.api_testing.schema_validator import infer_schema_from_example
        schema = infer_schema_from_example(None)
        self.assertEqual(schema["type"], "null")


class JsonSchemaAssertionTestCase(TestCase):
    """json_schema 断言类型测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='assertuser', password='testpass123')

    def _build_json_response(self, body, status_code=200):
        response = Response()
        response.status_code = status_code
        response._content = json.dumps(body).encode('utf-8')
        response.headers = CaseInsensitiveDict({'content-type': 'application/json'})
        return response

    def test_json_schema_assertion_pass(self):
        """json_schema 断言通过"""
        from apps.api_testing.utils import execute_assertions
        response = self._build_json_response({"id": 1, "name": "test"})
        assertions = [{
            'name': 'Schema Check',
            'type': 'json_schema',
            'schema': {
                'type': 'object',
                'properties': {'id': {'type': 'integer'}, 'name': {'type': 'string'}},
                'required': ['id', 'name'],
            },
        }]
        results = execute_assertions(response, assertions)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]['passed'])

    def test_json_schema_assertion_fail_missing_field(self):
        """json_schema 断言失败：缺必填字段"""
        from apps.api_testing.utils import execute_assertions
        response = self._build_json_response({"id": 1})
        assertions = [{
            'name': 'Schema Check',
            'type': 'json_schema',
            'schema': {
                'type': 'object',
                'properties': {'id': {'type': 'integer'}, 'name': {'type': 'string'}},
                'required': ['id', 'name'],
            },
        }]
        results = execute_assertions(response, assertions)
        self.assertFalse(results[0]['passed'])
        self.assertIn('校验失败', results[0]['actual'])

    def test_json_schema_assertion_fail_wrong_type(self):
        """json_schema 断言失败：类型错误"""
        from apps.api_testing.utils import execute_assertions
        response = self._build_json_response({"id": "not-int"})
        assertions = [{
            'name': 'Type Check',
            'type': 'json_schema',
            'schema': {
                'type': 'object',
                'properties': {'id': {'type': 'integer'}},
                'required': ['id'],
            },
        }]
        results = execute_assertions(response, assertions)
        self.assertFalse(results[0]['passed'])

    def test_json_schema_assertion_no_schema(self):
        """未提供 schema → 报错"""
        from apps.api_testing.utils import execute_assertions
        response = self._build_json_response({"id": 1})
        assertions = [{'name': 'Bad', 'type': 'json_schema'}]
        results = execute_assertions(response, assertions)
        self.assertFalse(results[0]['passed'])
        self.assertIn('schema', results[0]['error'])

    def test_json_schema_assertion_non_json_response(self):
        """非 JSON 响应 → 报错"""
        from apps.api_testing.utils import execute_assertions
        response = Response()
        response.status_code = 200
        response._content = b'<html>not json</html>'
        response.headers = CaseInsensitiveDict({'content-type': 'text/html'})
        assertions = [{
            'name': 'Schema Check',
            'type': 'json_schema',
            'schema': {'type': 'object'},
        }]
        results = execute_assertions(response, assertions)
        self.assertFalse(results[0]['passed'])
        self.assertIn('not JSON', results[0]['error'])

    def test_json_schema_assertion_with_expected_field(self):
        """通过 expected 字段传 schema（兼容）"""
        from apps.api_testing.utils import execute_assertions
        response = self._build_json_response({"id": 42})
        assertions = [{
            'name': 'Expected Schema',
            'type': 'json_schema',
            'expected': {
                'type': 'object',
                'properties': {'id': {'type': 'integer'}},
                'required': ['id'],
            },
        }]
        results = execute_assertions(response, assertions)
        self.assertTrue(results[0]['passed'])


class SwaggerImporterTestCase(TestCase):
    """Swagger/OpenAPI 导入器测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='swaggeruser', password='testpass123')
        self.project = Project.objects.create(category='api', 
            name='Swagger Project', project_type='HTTP', status='active', owner=self.user
        )

    def _get_swagger2_spec(self):
        """Swagger 2.0 规范"""
        return {
            "swagger": "2.0",
            "host": "api.example.com",
            "basePath": "/v1",
            "schemes": ["https"],
            "paths": {
                "/users": {
                    "get": {
                        "operationId": "listUsers",
                        "summary": "List all users",
                        "description": "Returns a list of users",
                        "parameters": [
                            {"name": "page", "in": "query", "type": "integer", "default": 1},
                            {"name": "X-API-Key", "in": "header", "type": "string", "default": ""},
                        ],
                        "responses": {
                            "200": {
                                "description": "Success",
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "data": {
                                            "type": "array",
                                            "items": {"$ref": "#/definitions/User"},
                                        },
                                        "total": {"type": "integer"},
                                    },
                                    "required": ["data", "total"],
                                },
                            }
                        },
                    },
                    "post": {
                        "operationId": "createUser",
                        "summary": "Create a user",
                        "parameters": [
                            {"name": "body", "in": "body", "schema": {"$ref": "#/definitions/User"}},
                        ],
                        "responses": {
                            "201": {
                                "description": "Created",
                                "schema": {"$ref": "#/definitions/User"},
                            }
                        },
                    },
                },
            },
            "definitions": {
                "User": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "name": {"type": "string"},
                        "email": {"type": "string"},
                    },
                    "required": ["id", "name"],
                },
            },
        }

    def _get_openapi3_spec(self):
        """OpenAPI 3.0 规范"""
        return {
            "openapi": "3.0.0",
            "info": {"title": "Test API", "version": "1.0.0"},
            "servers": [{"url": "https://api.example.com/v1"}],
            "paths": {
                "/products": {
                    "get": {
                        "operationId": "listProducts",
                        "summary": "List products",
                        "parameters": [
                            {"name": "category", "in": "query", "schema": {"type": "string"}, "default": "all"},
                        ],
                        "responses": {
                            "200": {
                                "description": "Success",
                                "content": {
                                    "application/json": {
                                        "schema": {"$ref": "#/components/schemas/ProductList"},
                                    }
                                },
                            }
                        },
                    },
                },
                "/products/{id}": {
                    "get": {
                        "operationId": "getProduct",
                        "summary": "Get product by ID",
                        "responses": {
                            "200": {
                                "description": "Success",
                                "content": {
                                    "application/json": {
                                        "schema": {"$ref": "#/components/schemas/Product"},
                                    }
                                },
                            }
                        },
                    },
                    "delete": {
                        "operationId": "deleteProduct",
                        "summary": "Delete product",
                        "responses": {
                            "204": {"description": "Deleted"},
                        },
                    },
                },
            },
            "components": {
                "schemas": {
                    "Product": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "integer"},
                            "name": {"type": "string"},
                            "price": {"type": "number"},
                        },
                        "required": ["id", "name"],
                    },
                    "ProductList": {
                        "type": "object",
                        "properties": {
                            "items": {
                                "type": "array",
                                "items": {"$ref": "#/components/schemas/Product"},
                            },
                            "count": {"type": "integer"},
                        },
                        "required": ["items", "count"],
                    },
                }
            },
        }

    def test_parse_swagger2_extract_endpoints(self):
        """Swagger 2.0 解析：提取接口列表"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        importer = SwaggerImporter(project=self.project, collection=None, created_by=self.user)
        items = importer.parse(self._get_swagger2_spec())
        self.assertEqual(len(items), 2)

        get_item = next(i for i in items if i.method == "GET")
        self.assertEqual(get_item.name, "listUsers")
        self.assertEqual(get_item.url, "https://api.example.com/v1/users")
        self.assertEqual(get_item.params, {"page": "1"})
        self.assertEqual(get_item.headers, {"X-API-Key": ""})

        post_item = next(i for i in items if i.method == "POST")
        self.assertEqual(post_item.name, "createUser")

    def test_parse_swagger2_extract_response_schema(self):
        """Swagger 2.0 解析：提取响应 schema（含 $ref 解析）"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        importer = SwaggerImporter(project=self.project, collection=None, created_by=self.user)
        items = importer.parse(self._get_swagger2_spec())

        get_item = next(i for i in items if i.method == "GET")
        schema = get_item.response_schema
        self.assertEqual(schema["type"], "object")
        self.assertIn("data", schema["properties"])
        self.assertIn("total", schema["properties"])

        # 验证 $ref 被正确解析
        data_prop = schema["properties"]["data"]
        self.assertEqual(data_prop["type"], "array")
        # items 中的 $ref 应被解析为 User schema
        user_schema = data_prop["items"]
        self.assertEqual(user_schema["type"], "object")
        self.assertIn("id", user_schema["properties"])
        self.assertIn("name", user_schema["properties"])

    def test_parse_openapi3_extract_endpoints(self):
        """OpenAPI 3.0 解析：提取接口列表"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        importer = SwaggerImporter(project=self.project, collection=None, created_by=self.user)
        items = importer.parse(self._get_openapi3_spec())
        self.assertEqual(len(items), 3)

        names = {i.name for i in items}
        self.assertIn("listProducts", names)
        self.assertIn("getProduct", names)
        self.assertIn("deleteProduct", names)

    def test_parse_openapi3_extract_response_schema(self):
        """OpenAPI 3.0 解析：提取响应 schema（含 $ref 解析）"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        importer = SwaggerImporter(project=self.project, collection=None, created_by=self.user)
        items = importer.parse(self._get_openapi3_spec())

        # getProduct 的 schema 应解析为 Product
        get_item = next(i for i in items if i.name == "getProduct")
        schema = get_item.response_schema
        self.assertEqual(schema["type"], "object")
        self.assertIn("id", schema["properties"])
        self.assertIn("price", schema["properties"])

        # listProducts 的 schema 应解析为 ProductList
        list_item = next(i for i in items if i.name == "listProducts")
        schema = list_item.response_schema
        self.assertEqual(schema["type"], "object")
        self.assertIn("items", schema["properties"])
        # items 数组中的 Product $ref 也应被解析
        items_prop = schema["properties"]["items"]
        self.assertEqual(items_prop["type"], "array")
        product_schema = items_prop["items"]
        self.assertEqual(product_schema["type"], "object")
        self.assertIn("name", product_schema["properties"])

    def test_parse_openapi3_no_response_schema(self):
        """无 200 响应的接口：response_schema 为空"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        importer = SwaggerImporter(project=self.project, collection=None, created_by=self.user)
        items = importer.parse(self._get_openapi3_spec())

        # deleteProduct 只有 204 响应
        delete_item = next(i for i in items if i.name == "deleteProduct")
        self.assertEqual(delete_item.response_schema, {})

    def test_import_swagger2_to_database(self):
        """Swagger 2.0 完整导入：接口 + response_schema 入库"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        importer = SwaggerImporter(
            project=self.project, collection=None, created_by=self.user,
            import_mode="add",
        )
        result = importer.import_data(self._get_swagger2_spec())

        self.assertEqual(result.total, 2)
        self.assertEqual(result.created, 2)
        self.assertEqual(result.failed, 0)

        # 验证数据库中的记录
        api_requests = ApiRequest.objects.filter(collection__project=self.project)
        self.assertEqual(api_requests.count(), 2)

        get_req = api_requests.get(method="GET")
        self.assertEqual(get_req.name, "listUsers")
        self.assertTrue(get_req.response_schema)  # 非空
        self.assertEqual(get_req.response_schema["type"], "object")

    def test_import_openapi3_to_database(self):
        """OpenAPI 3.0 完整导入"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        importer = SwaggerImporter(
            project=self.project, collection=None, created_by=self.user,
            import_mode="add",
        )
        result = importer.import_data(self._get_openapi3_spec())

        self.assertEqual(result.total, 3)
        self.assertEqual(result.created, 3)
        self.assertEqual(result.failed, 0)

        # 验证 response_schema 入库
        get_req = ApiRequest.objects.get(method="GET", url__contains="/products/{id}")
        self.assertTrue(get_req.response_schema)
        self.assertIn("id", get_req.response_schema["properties"])

    def test_import_skip_existing(self):
        """skip_existing 模式去重"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        # 第一次导入
        importer = SwaggerImporter(
            project=self.project, collection=None, created_by=self.user,
            import_mode="add",
        )
        importer.import_data(self._get_swagger2_spec())

        # 第二次导入（skip_existing）
        importer2 = SwaggerImporter(
            project=self.project, collection=None, created_by=self.user,
            import_mode="skip_existing",
        )
        result = importer2.import_data(self._get_swagger2_spec())
        self.assertEqual(result.created, 0)
        self.assertEqual(result.skipped, 2)

    def test_parse_invalid_data(self):
        """非 OpenAPI 格式数据 → 报错"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        importer = SwaggerImporter(project=self.project, collection=None, created_by=self.user)
        with self.assertRaises(ValueError):
            importer.parse({"random": "data"})

    def test_parse_non_dict(self):
        """非 dict 输入 → 报错"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        importer = SwaggerImporter(project=self.project, collection=None, created_by=self.user)
        with self.assertRaises(ValueError):
            importer.parse("not a dict")

    def test_get_importer_registry(self):
        """导入器注册表包含 swagger 和 openapi"""
        from apps.api_testing.importers import get_importer, SwaggerImporter as SI
        self.assertIs(get_importer("swagger"), SI)
        self.assertIs(get_importer("openapi"), SI)

    def test_circular_ref_resolution(self):
        """循环引用 $ref 解析：自引用 schema 不会栈溢出"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        spec = {
            "swagger": "2.0",
            "host": "api.example.com",
            "paths": {
                "/nodes": {
                    "get": {
                        "operationId": "getNode",
                        "responses": {
                            "200": {
                                "description": "OK",
                                "schema": {"$ref": "#/definitions/Node"},
                            }
                        },
                    },
                },
            },
            "definitions": {
                "Node": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "children": {
                            "type": "array",
                            "items": {"$ref": "#/definitions/Node"},  # 自引用
                        },
                    },
                },
            },
        }
        importer = SwaggerImporter(project=self.project, collection=None, created_by=self.user)
        items = importer.parse(spec)
        self.assertEqual(len(items), 1)
        item = items[0]
        # 验证 schema 已解析，children.items 标记为 _circular
        schema = item.response_schema
        self.assertIn("properties", schema)
        children = schema["properties"]["children"]
        self.assertEqual(children["type"], "array")
        items_schema = children.get("items", {})
        self.assertTrue(items_schema.get("_circular", False))

    def test_path_level_parameters_merged(self):
        """path 级别 parameters 合并到各操作"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        spec = {
            "swagger": "2.0",
            "host": "api.example.com",
            "paths": {
                "/users/{id}": {
                    "parameters": [
                        {"name": "id", "in": "path", "required": True, "type": "string"},
                        {"name": "X-Trace-Id", "in": "header", "type": "string"},
                    ],
                    "get": {
                        "operationId": "getUser",
                        "parameters": [
                            {"name": "fields", "in": "query", "type": "string"},
                        ],
                        "responses": {"200": {"description": "OK"}},
                    },
                    "delete": {
                        "operationId": "deleteUser",
                        # 无操作级参数，应继承 path 级全部参数
                        "responses": {"204": {"description": "Deleted"}},
                    },
                },
            },
        }
        importer = SwaggerImporter(project=self.project, collection=None, created_by=self.user)
        items = importer.parse(spec)
        self.assertEqual(len(items), 2)

        # GET: 操作级 fields 不应覆盖 path 级 id + X-Trace-Id
        get_item = next(it for it in items if it.method.upper() == "GET")
        self.assertIn("X-Trace-Id", get_item.headers)  # path 级 header
        self.assertIn("fields", get_item.params)       # 操作级 query

        # DELETE: 应继承 path 级 header
        delete_item = next(it for it in items if it.method.upper() == "DELETE")
        self.assertIn("X-Trace-Id", delete_item.headers)

    def test_operation_param_overrides_path_param(self):
        """操作级同名参数覆盖 path 级（不重复）"""
        from apps.api_testing.importers.swagger_importer import SwaggerImporter
        spec = {
            "swagger": "2.0",
            "host": "api.example.com",
            "paths": {
                "/search": {
                    "parameters": [
                        {"name": "q", "in": "query", "type": "string", "default": "path_default"},
                    ],
                    "get": {
                        "operationId": "search",
                        "parameters": [
                            {"name": "q", "in": "query", "type": "string", "default": "op_default"},
                        ],
                        "responses": {"200": {"description": "OK"}},
                    },
                },
            },
        }
        importer = SwaggerImporter(project=self.project, collection=None, created_by=self.user)
        items = importer.parse(spec)
        self.assertEqual(len(items), 1)
        # 操作级参数优先，值为 op_default 而非 path_default
        item = items[0]
        self.assertEqual(item.params.get("q"), "op_default")


class ApiRequestResponseSchemaFieldTestCase(TestCase):
    """ApiRequest.response_schema 字段测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='schemafield', password='testpass123')
        self.project = Project.objects.create(category='api', 
            name='Schema Project', project_type='HTTP', status='active', owner=self.user
        )
        self.collection = ApiCollection.objects.create(
            project=self.project, name='Test Collection'
        )

    def test_response_schema_default_empty(self):
        """response_schema 默认为空 dict"""
        req = ApiRequest.objects.create(
            collection=self.collection,
            name='Test API',
            method='GET',
            url='https://api.example.com/test',
            created_by=self.user,
        )
        self.assertEqual(req.response_schema, {})

    def test_response_schema_save_and_retrieve(self):
        """保存和读取 response_schema"""
        schema = {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "name": {"type": "string"},
            },
            "required": ["id", "name"],
        }
        req = ApiRequest.objects.create(
            collection=self.collection,
            name='Schema API',
            method='POST',
            url='https://api.example.com/create',
            created_by=self.user,
            response_schema=schema,
        )
        req.refresh_from_db()
        self.assertEqual(req.response_schema, schema)
        self.assertEqual(req.response_schema["properties"]["id"]["type"], "integer")

    def test_serializer_includes_response_schema(self):
        """序列化器包含 response_schema 字段"""
        from apps.api_testing.serializers import ApiRequestSerializer
        schema = {"type": "object", "properties": {"id": {"type": "integer"}}}
        req = ApiRequest.objects.create(
            collection=self.collection,
            name='Serializer Test',
            method='GET',
            url='https://api.example.com/ser',
            created_by=self.user,
            response_schema=schema,
        )
        serializer = ApiRequestSerializer(req)
        data = serializer.data
        self.assertIn('response_schema', data)
        self.assertEqual(data['response_schema'], schema)

    def test_import_batch_api_with_swagger(self):
        """通过 API 导入 Swagger 规范（含 response_schema）"""
        client = Client()
        client.force_login(self.user)

        swagger_spec = {
            "openapi": "3.0.0",
            "info": {"title": "API Import Test", "version": "1.0.0"},
            "servers": [{"url": "https://api.test.com"}],
            "paths": {
                "/items": {
                    "get": {
                        "operationId": "listItems",
                        "summary": "List items",
                        "responses": {
                            "200": {
                                "description": "OK",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "array",
                                            "items": {
                                                "type": "object",
                                                "properties": {"id": {"type": "integer"}},
                                                "required": ["id"],
                                            },
                                        }
                                    }
                                },
                            }
                        },
                    },
                },
            },
        }

        response = client.post(
            '/api/api-testing/requests/import-batch/',
            data=json.dumps({
                'project_id': self.project.id,
                'import_type': 'openapi',
                'import_mode': 'add',
                'data': swagger_spec,
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['statistics']['created'], 1)

        # 验证 response_schema 入库
        req = ApiRequest.objects.get(collection__project=self.project, name='listItems')
        self.assertTrue(req.response_schema)
        self.assertEqual(req.response_schema["type"], "array")


class ImportPreviewApiTestCase(TestCase):
    """两阶段导入 — import-preview API 测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='preview_user', password='secret123')
        self.client = Client()
        self.client.force_login(self.user)
        self.project = Project.objects.create(category='api', 
            name='Preview Project',
            project_type='HTTP',
            status='active',
            owner=self.user,
        )
        self.collection = ApiCollection.objects.create(
            name='Preview Collection',
            project=self.project,
        )
        self.preview_url = '/api/api-testing/requests/import-preview/'
        self.batch_url = '/api/api-testing/requests/import-batch/'

    def test_import_preview_postman(self):
        """预览 Postman Collection 返回 preview 列表，不写入数据库"""
        response = self.client.post(
            self.preview_url,
            data=json.dumps({
                "project_id": self.project.id,
                "collection_id": self.collection.id,
                "import_type": "postman",
                "import_mode": "add",
                "data": POSTMAN_COLLECTION,
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["import_type"], "postman")
        self.assertEqual(data["total"], 3)
        self.assertEqual(data["valid"], 3)
        self.assertEqual(data["invalid"], 0)
        self.assertEqual(len(data["preview"]), 3)
        # 验证 preview 条目包含关键字段
        first = data["preview"][0]
        self.assertIn("name", first)
        self.assertIn("method", first)
        self.assertIn("url", first)
        self.assertIn("duplicate", first)
        self.assertIn("will_skip", first)
        self.assertFalse(first["duplicate"])
        self.assertFalse(first["will_skip"])
        # 验证数据库未写入
        self.assertEqual(ApiRequest.objects.filter(collection=self.collection).count(), 0)

    def test_import_preview_har(self):
        """预览 HAR 数据"""
        response = self.client.post(
            self.preview_url,
            data=json.dumps({
                "project_id": self.project.id,
                "import_type": "har",
                "import_mode": "add",
                "data": HAR_DATA,
                "options": {"filter_domain": "api.example.com"},
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["valid"], 1)
        self.assertEqual(data["invalid"], 0)
        self.assertEqual(len(data["preview"]), 1)

    def test_import_preview_missing_project(self):
        """缺少 project_id 返回 400"""
        response = self.client.post(
            self.preview_url,
            data=json.dumps({
                "import_type": "postman",
                "data": POSTMAN_COLLECTION,
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_import_preview_missing_data(self):
        """缺少 data 字段返回 400"""
        response = self.client.post(
            self.preview_url,
            data=json.dumps({
                "project_id": self.project.id,
                "import_type": "postman",
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_import_preview_skip_existing_marks_duplicate(self):
        """skip_existing 模式标记重复条目"""
        # 先创建一个已有的接口
        ApiRequest.objects.create(
            collection=self.collection,
            name="Existing",
            method="GET",
            url="https://api.example.com/users/{{user_id}}",
            created_by=self.user,
        )
        response = self.client.post(
            self.preview_url,
            data=json.dumps({
                "project_id": self.project.id,
                "collection_id": self.collection.id,
                "import_type": "postman",
                "import_mode": "skip_existing",
                "data": POSTMAN_COLLECTION,
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        # 找到重复条目
        duplicate_items = [p for p in data["preview"] if p["duplicate"]]
        self.assertEqual(len(duplicate_items), 1)
        self.assertTrue(duplicate_items[0]["will_skip"])

    def test_two_phase_import_full_flow(self):
        """完整两阶段导入流程：预览 → 确认导入"""
        # 阶段一：预览
        preview_response = self.client.post(
            self.preview_url,
            data=json.dumps({
                "project_id": self.project.id,
                "collection_id": self.collection.id,
                "import_type": "postman",
                "import_mode": "add",
                "data": POSTMAN_COLLECTION,
            }),
            content_type="application/json",
        )
        self.assertEqual(preview_response.status_code, 200)
        preview_data = preview_response.json()
        self.assertEqual(len(preview_data["preview"]), 3)

        # 阶段二：确认导入（传入 preview_data）
        batch_response = self.client.post(
            self.batch_url,
            data=json.dumps({
                "project_id": self.project.id,
                "collection_id": self.collection.id,
                "import_type": "postman",
                "import_mode": "add",
                "preview_data": preview_data["preview"],
            }),
            content_type="application/json",
        )
        self.assertEqual(batch_response.status_code, 200)
        batch_data = batch_response.json()
        self.assertTrue(batch_data["success"])
        self.assertEqual(batch_data["created"], 3)
        self.assertEqual(batch_data["failed"], 0)
        # 验证数据库写入
        self.assertEqual(ApiRequest.objects.filter(collection=self.collection).count(), 3)

    def test_two_phase_import_skip_duplicates(self):
        """两阶段导入：跳过重复条目"""
        # 先创建一个已有接口
        ApiRequest.objects.create(
            collection=self.collection,
            name="Existing",
            method="GET",
            url="https://api.example.com/users/{{user_id}}",
            created_by=self.user,
        )

        # 阶段一：预览
        preview_response = self.client.post(
            self.preview_url,
            data=json.dumps({
                "project_id": self.project.id,
                "collection_id": self.collection.id,
                "import_type": "postman",
                "import_mode": "skip_existing",
                "data": POSTMAN_COLLECTION,
            }),
            content_type="application/json",
        )
        preview_data = preview_response.json()
        self.assertEqual(preview_data["total"], 3)

        # 阶段二：确认导入
        batch_response = self.client.post(
            self.batch_url,
            data=json.dumps({
                "project_id": self.project.id,
                "collection_id": self.collection.id,
                "import_type": "postman",
                "import_mode": "skip_existing",
                "preview_data": preview_data["preview"],
            }),
            content_type="application/json",
        )
        batch_data = batch_response.json()
        self.assertTrue(batch_data["success"])
        self.assertEqual(batch_data["created"], 2)
        self.assertEqual(batch_data["skipped"], 1)

    def test_two_phase_import_har(self):
        """两阶段导入 HAR 文件"""
        # 阶段一：预览
        preview_response = self.client.post(
            self.preview_url,
            data=json.dumps({
                "project_id": self.project.id,
                "collection_id": self.collection.id,
                "import_type": "har",
                "import_mode": "add",
                "data": HAR_DATA,
                "options": {"filter_domain": "api.example.com"},
            }),
            content_type="application/json",
        )
        preview_data = preview_response.json()
        self.assertEqual(preview_data["valid"], 1)

        # 阶段二：确认导入
        batch_response = self.client.post(
            self.batch_url,
            data=json.dumps({
                "project_id": self.project.id,
                "collection_id": self.collection.id,
                "import_type": "har",
                "import_mode": "add",
                "preview_data": preview_data["preview"],
            }),
            content_type="application/json",
        )
        batch_data = batch_response.json()
        self.assertEqual(batch_data["created"], 1)


class ImportResultPreviewTestCase(TestCase):
    """ImportResult 预览/导入字典格式测试"""

    def test_to_preview_dict(self):
        from apps.api_testing.importers.base import ImportResult
        result = ImportResult()
        result.total = 5
        result.preview = [{"name": "api1"}, {"name": "api2"}]
        result.errors = ["error1"]
        dict_out = result.to_preview_dict()
        self.assertEqual(dict_out["total"], 5)
        self.assertEqual(dict_out["valid"], 2)
        self.assertEqual(dict_out["invalid"], 1)
        self.assertEqual(len(dict_out["preview"]), 2)

    def test_to_import_dict(self):
        from apps.api_testing.importers.base import ImportResult
        result = ImportResult()
        result.created = 3
        result.skipped = 1
        result.failed = 0
        dict_out = result.to_import_dict()
        self.assertTrue(dict_out["success"])
        self.assertEqual(dict_out["created"], 3)
        self.assertEqual(dict_out["skipped"], 1)
        self.assertNotIn("preview", dict_out)

    def test_import_item_to_preview_dict(self):
        from apps.api_testing.importers.base import ImportItem
        item = ImportItem(
            name="Test API",
            method="POST",
            url="https://api.example.com/test",
            headers={"Content-Type": "application/json"},
        )
        preview = item.to_preview_dict()
        self.assertEqual(preview["name"], "Test API")
        self.assertEqual(preview["method"], "POST")
        self.assertIn("headers", preview)
        self.assertNotIn("created_by", preview)


class ScheduledTaskCalculateNextRunTests(TestCase):
    """P2-5：calculate_next_run 对非法 CRON 应捕获异常并返回 None（不再静默吞掉，改记 warning）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='sched_next_user', password='pass')

    def test_invalid_cron_returns_none_and_logs(self):
        from apps.api_testing.models import ScheduledTask
        task = ScheduledTask.objects.create(
            name='bad-cron',
            task_type='TEST_SUITE',
            trigger_type='CRON',
            cron_expression='not a valid cron ***',
            created_by=self.user,
        )
        with self.assertLogs('apps.api_testing.models', level='WARNING') as cm:
            result = task.calculate_next_run()
        self.assertIsNone(result)
        self.assertTrue(any('calculate_next_run' in msg for msg in cm.output))

    def test_valid_cron_returns_datetime(self):
        from apps.api_testing.models import ScheduledTask
        task = ScheduledTask.objects.create(
            name='good-cron',
            task_type='TEST_SUITE',
            trigger_type='CRON',
            cron_expression='*/5 * * * *',
            created_by=self.user,
        )
        result = task.calculate_next_run()
        self.assertIsNotNone(result)
