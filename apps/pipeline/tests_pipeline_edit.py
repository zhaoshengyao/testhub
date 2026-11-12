"""流水线编辑功能（PUT /api/pipeline/runs/<id>/）测试

覆盖（2026-10-13 新增）：
1. 终态（failed / created / completed）可编辑配置并落库；
2. 运行中（analyzing）编辑 → 400，防止 worker 读到新旧混合配置；
3. 接口扫描凭据留空 = 沿用旧密文 credentials_enc（前端密码框不回显）；
4. 填写新凭据 = 重新加密覆盖（解密后应为新值）；
5. 关闭接口扫描 = 清掉旧密文，不残留；
6. 校验复用创建序列化器：非可见项目 / text 模式缺需求文本均 400。
"""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework import status

from apps.pipeline.models import PipelineRun

User = get_user_model()


@override_settings(IS_TESTING=True)
class PipelineRunEditTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pl_edit_test', password='pass')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        from apps.projects.models import Project
        self.project = Project.objects.create(name='编辑测试项目', owner=self.user)
        self.run = PipelineRun.objects.create(
            name='待编辑流水线',
            project=self.project,
            created_by=self.user,
            source='text',
            input_config={
                'source': 'text',
                'requirement_text': '旧需求文本',
                'target_url': '',
                'ai_instruction': '旧指令',
                'api_scan': {},
                'ui_automation': {},
            },
            options={'auto_review': True},
            status='failed',
        )

    def _edit_payload(self, **over):
        payload = {
            'name': '改过的流水线',
            'project_id': self.project.id,
            'source': 'text',
            'requirement_text': '新需求文本',
            'ai_instruction': '新指令',
            'auto_review': False,
        }
        payload.update(over)
        return payload

    def test_edit_failed_run_updates_config(self):
        """failed 终态可编辑，name/需求文本/指令/auto_review 全部落库"""
        resp = self.client.put(f'/api/pipeline/runs/{self.run.id}/',
                               self._edit_payload(), format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.run.refresh_from_db()
        self.assertEqual(self.run.name, '改过的流水线')
        self.assertEqual(self.run.input_config['requirement_text'], '新需求文本')
        self.assertEqual(self.run.input_config['ai_instruction'], '新指令')
        self.assertFalse(self.run.options['auto_review'])
        # 编辑不改变运行状态与产物
        self.assertEqual(self.run.status, 'failed')

    def test_edit_created_and_completed_allowed(self):
        """created / completed 终态同样允许编辑"""
        for st in ('created', 'completed'):
            self.run.status = st
            self.run.save(update_fields=['status'])
            resp = self.client.put(f'/api/pipeline/runs/{self.run.id}/',
                                   self._edit_payload(), format='json')
            self.assertEqual(resp.status_code, status.HTTP_200_OK, st)

    def test_edit_running_run_rejected(self):
        """运行中编辑 → 400（worker 会读到新旧混合配置）"""
        self.run.status = 'analyzing'
        self.run.save(update_fields=['status'])
        resp = self.client.put(f'/api/pipeline/runs/{self.run.id}/',
                               self._edit_payload(), format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('不允许编辑', resp.data['detail'])
        self.run.refresh_from_db()
        self.assertEqual(self.run.input_config['requirement_text'], '旧需求文本')

    def test_credentials_blank_keeps_old_ciphertext(self):
        """凭据留空 = 沿用旧密文（前端密码框不回显，空值表示不修改）"""
        from apps.api_testing.crypto import VariableCrypto
        enc = VariableCrypto().encrypt('{"account": "admin", "password": "old123"}')
        self.run.input_config['api_scan'] = {
            'enabled': True, 'api_project_id': self.project.id,
            'strategy': 'manual', 'credentials_enc': enc,
        }
        self.run.save(update_fields=['input_config'])

        resp = self.client.put(f'/api/pipeline/runs/{self.run.id}/', self._edit_payload(
            api_scan={'enabled': True, 'api_project_id': self.project.id, 'strategy': 'manual'},
        ), format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.run.refresh_from_db()
        self.assertEqual(self.run.input_config['api_scan']['credentials_enc'], enc)

    def test_new_credentials_overwrite_ciphertext(self):
        """填写新凭据 = 重新加密，解密后应为新值"""
        from apps.api_testing.crypto import VariableCrypto
        import json as _json
        enc = VariableCrypto().encrypt('{"account": "admin", "password": "old123"}')
        self.run.input_config['api_scan'] = {
            'enabled': True, 'api_project_id': self.project.id,
            'strategy': 'manual', 'credentials_enc': enc,
        }
        self.run.save(update_fields=['input_config'])

        resp = self.client.put(f'/api/pipeline/runs/{self.run.id}/', self._edit_payload(
            api_scan={
                'enabled': True, 'api_project_id': self.project.id, 'strategy': 'manual',
                'account': 'root', 'password': 'new456',
            },
        ), format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.run.refresh_from_db()
        new_enc = self.run.input_config['api_scan']['credentials_enc']
        self.assertNotEqual(new_enc, enc)
        decrypted = _json.loads(VariableCrypto().decrypt(new_enc))
        self.assertEqual(decrypted, {'account': 'root', 'password': 'new456'})

    def test_disabling_api_scan_clears_ciphertext(self):
        """关闭接口扫描 = 清掉旧密文，不残留"""
        from apps.api_testing.crypto import VariableCrypto
        enc = VariableCrypto().encrypt('{"account": "admin", "password": "old123"}')
        self.run.input_config['api_scan'] = {
            'enabled': True, 'api_project_id': self.project.id,
            'strategy': 'manual', 'credentials_enc': enc,
        }
        self.run.save(update_fields=['input_config'])

        resp = self.client.put(f'/api/pipeline/runs/{self.run.id}/', self._edit_payload(
            api_scan={'enabled': False},
        ), format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.run.refresh_from_db()
        self.assertNotIn('credentials_enc', self.run.input_config['api_scan'])

    def test_edit_reuses_create_validation(self):
        """校验复用创建序列化器：非可见项目 / text 缺需求文本均 400"""
        from apps.projects.models import Project
        other = User.objects.create_user(username='pl_edit_other', password='pass')
        other_project = Project.objects.create(name='他人项目', owner=other)
        resp = self.client.put(f'/api/pipeline/runs/{self.run.id}/',
                               self._edit_payload(project_id=other_project.id), format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        resp = self.client.put(f'/api/pipeline/runs/{self.run.id}/',
                               self._edit_payload(requirement_text=''), format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_edit_ai_recognition_switches_source(self):
        """source 可切换为 ai_recognition，target_url 落库"""
        resp = self.client.put(f'/api/pipeline/runs/{self.run.id}/', self._edit_payload(
            source='ai_recognition', requirement_text='', target_url='http://192.168.2.33:1236/',
        ), format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.run.refresh_from_db()
        self.assertEqual(self.run.source, 'ai_recognition')
        self.assertEqual(self.run.input_config['target_url'], 'http://192.168.2.33:1236/')

    def test_response_strips_credentials(self):
        """编辑响应不得泄露密文（to_representation 剥离 credentials_enc）"""
        from apps.api_testing.crypto import VariableCrypto
        enc = VariableCrypto().encrypt('{"account": "admin", "password": "old123"}')
        self.run.input_config['api_scan'] = {
            'enabled': True, 'api_project_id': self.project.id,
            'strategy': 'manual', 'credentials_enc': enc,
        }
        self.run.save(update_fields=['input_config'])
        resp = self.client.put(f'/api/pipeline/runs/{self.run.id}/',
                               self._edit_payload(), format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertNotIn('credentials_enc', resp.data['input_config']['api_scan'])
