# -*- coding: utf-8 -*-
import os

from django.db import models as django_models
from django.http import FileResponse, HttpResponse, HttpResponseNotFound
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.core import long_task as lt
from apps.core.pagination import StandardPagination
from apps.core.security import verify_report_token
from apps.projects.models import Project, ProjectEnvironment

from .api_snapshot import rebuild_form_config
from .baseline import build_trend, compare_runs
from .models import PerfBaseline, PerfMetricSample, PerfScenario, PerfScheduledTask, PerfTestRun
from .runner import PerfLaunchError, launch_perf_run
from .serializers import (
    PerfBaselineSerializer,
    PerfMetricSampleSerializer,
    PerfScenarioSerializer,
    PerfScheduledTaskSerializer,
    PerfTestRunSerializer,
)
from .services import MODULE


def _visible_projects(user):
    """用户可见的项目（owner 或 member），与 api_testing 权限范式一致。"""
    return Project.objects.filter(
        django_models.Q(owner=user) | django_models.Q(members=user)
    ).distinct()


class PerfScenarioViewSet(viewsets.ModelViewSet):
    """压测场景 CRUD + 执行。"""
    serializer_class = PerfScenarioSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['project', 'mode']
    search_fields = ['name', 'description']

    def get_queryset(self):
        return PerfScenario.objects.filter(
            project__in=_visible_projects(self.request.user)
        ).select_related('project', 'created_by').order_by('-updated_at')

    @action(detail=False, methods=['post'])
    def preview_tasks(self, request):
        """把 ``tasks=[{request_id, weight}]`` 解析成压测任务预览（保存前所见即所得）。

        前端选完接口后调它渲染"将压测的请求"，并在接口用到暂不支持的能力时**由服务端**
        给出原因 —— 避免前端另写一套判断（同一语义两份实现必然分叉）。
        """
        project_id = request.data.get('project')
        if not project_id:
            return Response({'detail': '请先选择所属项目'}, status=400)

        try:
            form_config = rebuild_form_config(int(project_id), request.data.get('tasks'))
        except (ValueError, TypeError) as exc:
            return Response({'detail': str(exc)}, status=400)
        return Response(form_config)

    @action(detail=True, methods=['post'])
    def execute(self, request, pk=None):
        """对场景发起一次压测执行（异步，longrun 队列）。

        ⚠️ 执行语义**不在本视图** —— 一律委派给 ``runner.launch_perf_run``
        （定时调度、立即执行一次共用同一入口）。视图只负责请求体解析与 HTTP 状态映射，
        避免"同一语义写两遍"（PITFALLS #3）。
        """
        scenario = self.get_object()

        environment = None
        environment_id = request.data.get('environment_id')
        if environment_id:
            environment = ProjectEnvironment.objects.filter(
                id=environment_id, project=scenario.project,
            ).first()
            if environment is None:
                return Response({'detail': '目标环境不存在或不属于该项目'}, status=400)

        try:
            run = launch_perf_run(
                scenario=scenario,
                environment=environment,
                users=request.data.get('users'),
                spawn_rate=request.data.get('spawn_rate'),
                run_time=request.data.get('run_time'),
                trigger_type=PerfTestRun.TRIGGER_MANUAL,
                created_by=request.user,
            )
        except PerfLaunchError as exc:
            return Response({'detail': str(exc)}, status=400)

        serializer = PerfTestRunSerializer(run, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'])
    def trend(self, request, pk=None):
        """该场景最近 N 次**成功**执行的指标序列（升序，直接喂 ECharts）。

        ⚠️ 分页默认 20、``?page_size`` 上限 1000 —— 本接口不用分页而用显式 ``limit``
        （默认 20，硬上限 100），只取成功执行，倒序取 N 后**反转**成升序。

        ⚠️ **还要排掉"空汇总"的成功执行**：``status=success`` 只说明任务跑完了，不代表
        采到了数据（locust 没产出 CSV 时 ``stats_summary`` 会是 ``{}``）。这种 run 若进
        趋势，图上就是一个**全空点**（P95/RPS 全 null），既占掉 ``limit`` 的名额，也让
        ``count`` 虚高。所以按"有没有汇总"再筛一道 —— 口径与序列化器校验基线时一致。

        🔒 双重过滤：``self.get_object()`` 已限定场景可见；run 再按可见项目过滤
        （不复用"按 id 直查"，避免越权读到他人项目的执行数据）。
        """
        scenario = self.get_object()

        try:
            limit = int(request.query_params.get('limit', 20))
        except (TypeError, ValueError):
            limit = 20
        limit = max(1, min(limit, 100))

        runs = list(
            PerfTestRun.objects.filter(
                scenario=scenario,
                status=PerfTestRun.STATUS_SUCCESS,
                project__in=_visible_projects(request.user),
            ).exclude(
                stats_summary={},
            ).select_related('environment').order_by('-finished_at')[:limit]
        )
        runs.reverse()  # 倒序取最近 N 条 → 反转成时间升序
        return Response({
            'scenario': scenario.id,
            'scenario_name': scenario.name,
            'count': len(runs),
            'points': build_trend(runs),
        })


class PerfScheduledTaskViewSet(viewsets.ModelViewSet):
    """压测定时任务 CRUD + 启用/暂停/立即执行一次（P4-a）。"""
    serializer_class = PerfScheduledTaskSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['project', 'scenario', 'status', 'trigger_type']
    search_fields = ['name', 'description']

    def get_queryset(self):
        return PerfScheduledTask.objects.filter(
            project__in=_visible_projects(self.request.user)
        ).select_related('project', 'scenario', 'environment', 'created_by').order_by('-created_at')

    @action(detail=True, methods=['post'])
    def activate(self, request, pk=None):
        """启用任务：**必须重算 ``next_run_time``**。

        漏了这一步任务会永远不触发，且不报任何错（``should_run_now()`` 在
        ``next_run_time is None`` 时恒为 False）—— 又一个静默失效，见模型注释。
        """
        task = self.get_object()
        task.status = PerfScheduledTask.STATUS_ACTIVE
        task.next_run_time = task.calculate_next_run()
        if task.next_run_time is None:
            return Response(
                {'detail': '触发规则解析不出下次执行时间，请检查 CRON 表达式 / 间隔 / '
                           '单次执行时间（不能是过去的时间）'},
                status=400,
            )
        task.error_message = ''
        task.save(update_fields=['status', 'next_run_time', 'error_message', 'updated_at'])
        return Response(PerfScheduledTaskSerializer(task, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def pause(self, request, pk=None):
        """暂停任务：``next_run_time`` 置空（暂停即无下次）。"""
        task = self.get_object()
        task.status = PerfScheduledTask.STATUS_PAUSED
        task.next_run_time = None
        task.save(update_fields=['status', 'next_run_time', 'updated_at'])
        return Response(PerfScheduledTaskSerializer(task, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def run_now(self, request, pk=None):
        """立即执行一次（人工兜底，不等调度器）。

        ⚠️ 不走 ``scenarios/{id}/execute/``：那条路是本任务的**计数/最近结果之外**的执行，
        页面上的 ``total_runs`` / ``last_result`` 会长期不动，看着像坏了。这里同步更新
        本任务的计数，与本任务的历史口径一致。

        用的 ``trigger_type`` 是 ``manual``（人点的），不是 ``scheduled`` —— 触发方式如实记录。
        """
        task = self.get_object()
        try:
            run = launch_perf_run(
                scenario=task.scenario, environment=task.environment,
                users=task.users, spawn_rate=task.spawn_rate, run_time=task.run_time,
                trigger_type=PerfTestRun.TRIGGER_MANUAL, created_by=request.user,
            )
        except PerfLaunchError as exc:
            # 与调度器同一套语义：跳过 ≠ 失败，但要留痕且计数（保持三者之和 = total_runs）
            task.total_runs += 1
            task.skipped_runs += 1
            task.last_result = {'status': 'skipped', 'reason': str(exc), 'trigger': 'manual'}
            task.save(update_fields=[
                'total_runs', 'skipped_runs', 'last_result', 'updated_at',
            ])
            return Response({'detail': str(exc)}, status=400)

        task.total_runs += 1
        task.successful_runs += 1
        task.last_run_time = timezone.now()
        task.last_result = {'status': 'launched', 'run_id': run.id, 'trigger': 'manual'}
        task.save(update_fields=[
            'total_runs', 'successful_runs', 'last_run_time', 'last_result', 'updated_at',
        ])
        serializer = PerfTestRunSerializer(run, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class PerfTestRunViewSet(viewsets.ModelViewSet):
    """压测执行记录（只读 + 取消）。"""
    serializer_class = PerfTestRunSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['project', 'scenario', 'status', 'trigger_type']
    http_method_names = ['get', 'post', 'head', 'options']

    def get_queryset(self):
        return PerfTestRun.objects.filter(
            project__in=_visible_projects(self.request.user)
        ).select_related('project', 'scenario', 'environment', 'created_by').order_by('-created_at')

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        """请求取消：写 CANCEL 哨兵文件（执行引擎检测到后杀 locust 进程树）。"""
        run = self.get_object()
        if run.status not in (PerfTestRun.STATUS_PENDING, PerfTestRun.STATUS_RUNNING):
            return Response({'detail': '当前状态不可取消'}, status=400)

        lt.request_cancel(MODULE, run.id)
        # pending（尚未被 worker 消费）时直接终结，避免任务堆积后仍被拉起
        if run.status == PerfTestRun.STATUS_PENDING:
            run.status = PerfTestRun.STATUS_CANCELLED
            run.finished_at = timezone.now()
            run.save(update_fields=['status', 'finished_at'])
        return Response({'detail': '已请求取消'})


class PerfMetricSampleViewSet(viewsets.ReadOnlyModelViewSet):
    """压测采样点（实时曲线数据源）。"""
    serializer_class = PerfMetricSampleSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['run']

    def get_queryset(self):
        return PerfMetricSample.objects.filter(
            run__project__in=_visible_projects(self.request.user)
        ).select_related('run').order_by('elapsed')


class PerfBaselineViewSet(viewsets.ModelViewSet):
    """性能基线 CRUD + 与某次执行对比（P4-b）。

    对比是**纯计算**（读两份 stats_summary），不落库、无独立结果表 —— 避免与 run
    数据冗余、也避免口径变化后旧结果变陈旧。
    """
    serializer_class = PerfBaselineSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['project', 'scenario']
    search_fields = ['name', 'note']

    def get_queryset(self):
        return PerfBaseline.objects.filter(
            project__in=_visible_projects(self.request.user)
        ).select_related(
            'project', 'scenario', 'baseline_run', 'baseline_run__environment', 'created_by',
        ).order_by('-created_at')

    @action(detail=True, methods=['post'])
    def compare(self, request, pk=None):
        """把一次目标执行与基线对比。

        🔒 **越权过滤（必须）**：``baseline`` 本身已按可见项目过滤，但 ``run_id`` 是
        请求方指定的 —— 必须单独限定在可见项目内，否则知道 id 就能读到**他人项目**的
        压测数据（IDOR）。不可见 → **404**（不是 400，避免泄露"该 id 是否存在"）。
        """
        baseline = self.get_object()

        run_id = request.data.get('run_id')
        if not run_id:
            return Response({'detail': '请提供要对比的执行记录 run_id'}, status=400)

        target_run = PerfTestRun.objects.filter(
            id=run_id, project__in=_visible_projects(request.user),
        ).select_related('environment').first()
        if target_run is None:
            return Response({'detail': '执行记录不存在'}, status=status.HTTP_404_NOT_FOUND)

        result = compare_runs(baseline.baseline_run, target_run, baseline.threshold_rules)
        return Response(result)


# --------------------------------------------------------------------------- #
# 签名报告下载
# --------------------------------------------------------------------------- #

_CSV_WHITELIST = {
    'locust_stats.csv',
    'locust_stats_history.csv',
    'locust_failures.csv',
    'locust_exceptions.csv',
}


def perf_test_run_report(request, pk):
    """（签名鉴权）下载压测报告：HTML 报告或 locust CSV。

    token 由 PerfTestRunSerializer 生成（scope='perf'，1 小时有效），
    等价于「对该执行记录有访问权限」的成员级鉴权，可限时分享。
    """
    run = get_object_or_404(PerfTestRun, pk=pk)

    token = request.GET.get('token')
    if not (token and verify_report_token(token, pk, scope='perf')):
        return HttpResponse('报告访问被拒绝：缺少或无效 token', status=403)

    artifacts = run.artifacts or {}
    file = request.GET.get('file', 'report.html')

    if file == 'report.html':
        path = artifacts.get('html_report')
        content_type = 'text/html; charset=utf-8'
    else:
        base = os.path.basename(file)
        if base not in _CSV_WHITELIST:
            return HttpResponseNotFound('报告文件不存在')
        csv_dir = artifacts.get('csv_dir')
        path = os.path.join(csv_dir, base) if csv_dir else None
        content_type = 'text/csv; charset=utf-8'

    if not path or not os.path.isfile(path):
        return HttpResponseNotFound('报告文件不存在')

    file_handle = open(path, 'rb')
    return FileResponse(file_handle, content_type=content_type)
