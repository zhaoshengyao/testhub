# -*- coding: utf-8 -*-
"""
Reviews 应用测试：用例评审流程
"""
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.projects.models import Project
from apps.testcases.models import TestCase as TestCaseModel
from apps.reviews.models import TestCaseReview, ReviewAssignment, ReviewTemplate

User = get_user_model()


class ReviewCRUDTest(TestCase):
    """评审 CRUD 测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='reviewuser', email='rv@e.com', password='RV123!')
        self.project = Project.objects.create(name='Review Proj', owner=self.user)
        self.testcase = TestCaseModel.objects.create(
            title='TC for Review', project=self.project,
            expected_result='Should pass', author=self.user
        )
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_create_review(self):
        """测试创建评审"""
        response = self.client.post('/api/reviews/reviews/', {
            'title': 'Sprint 1 Review',
            'description': 'Review sprint 1 test cases',
            'priority': 'high',
            'deadline': '2026-12-31 23:59:59',
            'projects': [self.project.id],
            'testcases': [self.testcase.id]
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['title'], 'Sprint 1 Review')

    def test_list_reviews(self):
        """测试评审列表"""
        review = TestCaseReview.objects.create(
            title='List Review', creator=self.user)
        review.projects.add(self.project)
        response = self.client.get('/api/reviews/reviews/')
        self.assertEqual(response.status_code, 200)

    def test_retrieve_review(self):
        """测试获取评审详情"""
        review = TestCaseReview.objects.create(
            title='Detail Review', creator=self.user)
        response = self.client.get(f'/api/reviews/reviews/{review.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['title'], 'Detail Review')

    def test_update_review_status(self):
        """测试更新评审状态"""
        review = TestCaseReview.objects.create(
            title='Status Review', creator=self.user)
        response = self.client.patch(f'/api/reviews/reviews/{review.id}/', {
            'status': 'in_progress'
        }, format='json')
        self.assertEqual(response.status_code, 200)
        review.refresh_from_db()
        self.assertEqual(review.status, 'in_progress')

    def test_filter_reviews_by_status(self):
        """测试按状态过滤"""
        TestCaseReview.objects.create(title='Pending', creator=self.user, status='pending')
        TestCaseReview.objects.create(title='Approved', creator=self.user, status='approved')
        response = self.client.get('/api/reviews/reviews/?status=pending')
        self.assertEqual(response.status_code, 200)

    def test_delete_review(self):
        """测试删除评审"""
        review = TestCaseReview.objects.create(title='Delete Me', creator=self.user)
        response = self.client.delete(f'/api/reviews/reviews/{review.id}/')
        self.assertEqual(response.status_code, 204)


class ReviewAssignmentTest(TestCase):
    """评审分配测试"""

    def setUp(self):
        self.client = APIClient()
        self.creator = User.objects.create_user(
            username='creator', email='cr@e.com', password='CR123!')
        self.reviewer = User.objects.create_user(
            username='reviewer1', email='rv1@e.com', password='RV1!')
        self.project = Project.objects.create(name='Assign Proj', owner=self.creator)
        self.review = TestCaseReview.objects.create(
            title='Assign Review', creator=self.creator)
        refresh = RefreshToken.for_user(self.creator)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_assign_reviewers(self):
        """测试分配评审人员"""
        response = self.client.post(f'/api/reviews/reviews/{self.review.id}/assign_reviewers/', {
            'reviewer_ids': [self.reviewer.id]
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            ReviewAssignment.objects.filter(review=self.review, reviewer=self.reviewer).exists()
        )

    def test_default_assignment_status(self):
        """测试默认分配状态"""
        ReviewAssignment.objects.create(review=self.review, reviewer=self.reviewer)
        assignment = ReviewAssignment.objects.get(review=self.review, reviewer=self.reviewer)
        self.assertEqual(assignment.status, 'pending')


class ReviewTemplateTest(TestCase):
    """评审模板测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='tpluser', email='t@e.com', password='T123!')

    def test_create_template(self):
        """测试创建模板"""
        template = ReviewTemplate.objects.create(
            name='Standard Template',
            creator=self.user,
            checklist=['步骤正确?', '预期结果合理?', '优先级合适?']
        )
        self.assertEqual(template.name, 'Standard Template')
        self.assertEqual(len(template.checklist), 3)
        self.assertTrue(template.is_active)

    def test_template_default_checklist(self):
        """测试默认 checklist"""
        template = ReviewTemplate.objects.create(
            name='Default Checklist', creator=self.user)
        self.assertEqual(template.checklist, [])


class ReviewCommentTest(TestCase):
    """评审意见测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='cmtuser', email='cm@e.com', password='CM123!')
        self.project = Project.objects.create(name='Cmt Proj', owner=self.user)
        self.testcase = TestCaseModel.objects.create(
            title='Cmt TC', project=self.project,
            expected_result='OK', author=self.user)
        self.review = TestCaseReview.objects.create(
            title='Cmt Review', creator=self.user)
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_create_comment(self):
        """测试创建评审意见"""
        response = self.client.post('/api/reviews/review-comments/', {
            'review': self.review.id,
            'testcase': self.testcase.id,
            'comment_type': 'testcase',
            'content': 'This step needs more detail'
        }, format='json')
        self.assertEqual(response.status_code, 201)

    def test_list_comments(self):
        """测试意见列表"""
        response = self.client.get('/api/reviews/review-comments/')
        self.assertEqual(response.status_code, 200)


class BuiltinReviewTemplateTest(TestCase):
    """系统内置评审模板"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='builtinuser', email='b@e.com', password='B123!')
        self.project = Project.objects.create(name='Builtin Proj', owner=self.user)
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_migration_seeds_five_builtin_templates(self):
        """迁移预置 5 套模板，均无归属用户且带检查清单"""
        builtins = ReviewTemplate.objects.filter(is_builtin=True)
        self.assertEqual(builtins.count(), 5)
        self.assertTrue(all(t.creator_id is None for t in builtins))
        self.assertTrue(all(t.checklist for t in builtins))
        self.assertTrue(all(t.is_active for t in builtins))

    def test_builtin_visible_with_project_filter(self):
        """内置模板按项目筛选时依然可见，且空创建人序列化不报错"""
        response = self.client.get('/api/reviews/review-templates/', {
            'project': self.project.id,
        })
        self.assertEqual(response.status_code, 200)
        rows = response.data.get('results', response.data)
        builtins = [row for row in rows if row.get('is_builtin')]
        self.assertEqual(len(builtins), 5)
        self.assertTrue(all(row.get('creator') is None for row in builtins))
        self.assertTrue(all(row.get('project') == [] for row in builtins))

    def test_cannot_update_builtin_template(self):
        """内置模板不允许通过接口修改"""
        template = ReviewTemplate.objects.filter(is_builtin=True).first()
        response = self.client.patch(
            f'/api/reviews/review-templates/{template.id}/',
            {'name': 'Modified Builtin'}, format='json')
        self.assertEqual(response.status_code, 403)
        template.refresh_from_db()
        self.assertNotEqual(template.name, 'Modified Builtin')

    def test_cannot_delete_builtin_template(self):
        """内置模板不允许通过接口删除"""
        template = ReviewTemplate.objects.filter(is_builtin=True).first()
        response = self.client.delete(f'/api/reviews/review-templates/{template.id}/')
        self.assertEqual(response.status_code, 403)
        self.assertTrue(ReviewTemplate.objects.filter(id=template.id).exists())

    def test_user_template_remains_editable(self):
        """用户自建模板不受内置模板写保护影响"""
        response = self.client.post('/api/reviews/review-templates/', {
            'name': 'Custom Template',
            'project': [self.project.id],
            'checklist': ['步骤清晰?'],
            'default_reviewers': [self.user.id],
        }, format='json')
        self.assertEqual(response.status_code, 201)
        template_id = ReviewTemplate.objects.get(name='Custom Template').id
        response = self.client.patch(
            f'/api/reviews/review-templates/{template_id}/',
            {'description': 'updated'}, format='json')
        self.assertEqual(response.status_code, 200)
