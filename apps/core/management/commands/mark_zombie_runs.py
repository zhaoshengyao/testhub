# -*- coding: utf-8 -*-
"""僵尸任务判定（方案 R15）。

长任务跑在独立 worker 进程里，进程崩溃 / 被强杀 / 机器重启后，DB 里的
``status='running'`` 会**永久卡住**，前端一直显示"执行中"，用户以为还在跑。

本命令把这类"不可能还在跑"的记录改判为 ``failed``，并同步推 WS 让前端即时刷新。

四类判据
--------
=========== ========================================== ==========================
场景        判据                                        处置
=========== ========================================== ==========================
running     ``last_heartbeat`` 早于 now-N 分钟（默认 30）  → failed，文案"疑似已中断"
running     ``last_heartbeat`` 为空（心跳未启用/老数据）   → failed，同上
            且 ``started_at`` 早于 now-N 分钟
running     ``cancel_requested=True`` 且心跳早于          → failed，文案"已请求终止但
            now-C 分钟（默认 2）                          worker 未消费"【短阈值】
pending     ``created_at`` 早于 now-M 分钟（默认 60）     → failed，文案指向 worker 未启动
=========== ========================================== ==========================

⚠️ 短阈值判据（2026-11-24）：用户点强制终止只是写 ``cancel_requested`` 标志，
   依赖 worker 在下一阶段边界消费。若此时用户重启服务/杀掉 worker，标志成孤儿，
   状态永远卡在运行中。30 分钟默认阈值太长（用户体验："重启后还在进行中"），
   故对"已请求取消"的 run 用 C 分钟短阈值快速回收。


⚠️ 默认 **dry-run**，必须显式 ``--yes`` 才落库（与项目「危险操作先确认」铁律一致）。

覆盖模块
--------
perf / security：``STATUS_RUNNING`` 为单值，完成时间字段 ``finished_at``。
pipeline：``STATUS_RUNNING`` 是 6 个运行态的元组，完成时间字段 ``completed_at``，
判死后额外把失败阶段写进 ``artifacts.failed_stage``（前端步骤条据此定位），
``queued`` 作为 pending 判据（retry 占位后长时间未被 worker 领取）。
"""
from collections import OrderedDict
from datetime import timedelta

from django.apps import apps as django_apps
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

#: module → (app_label, model_name, ws module, 展示名)
MODULE_CONFIG = OrderedDict([
    ('perf', ('perf_testing', 'PerfTestRun', 'perf', '性能测试')),
    ('security', ('security_testing', 'ScanRun', 'security', '安全扫描')),
    ('pipeline', ('pipeline', 'PipelineRun', 'pipeline', '流水线')),
    ('automation_flow', ('automation_flow', 'AutomationFlowRun',
                         'automation_flow_flow', '自动化编排')),
])

#: pending 未被领取时的排查提示（各模块 worker 不同）
PENDING_HINTS = {
    'perf': '（manage.py check_external_tools --check-longrun）',
    'security': '（manage.py check_external_tools --check-longrun）',
    'pipeline': '（确认 Celery worker 已启动：manage.py check_external_tools）',
    'automation_flow': '（确认 Celery worker 已启动：manage.py check_external_tools）',
}

#: pending 判据用的时间戳字段。
#: pipeline 必须用 last_heartbeat 而非 created_at —— retry 重跑时 created_at 还是
#: 很久以前的老值（状态才刚翻成 queued），用 created_at 会把刚入队的 run 立刻误判。
#: automation_flow 同理由（retry_flow 会刷新 last_heartbeat）。
PENDING_TIMESTAMP = {
    'perf': 'created_at',
    'security': 'created_at',
    'pipeline': 'last_heartbeat',
    'automation_flow': 'last_heartbeat',
}


class Command(BaseCommand):
    help = '把僵尸长任务（无心跳的 running / 从未被领取的 pending）改判为 failed（默认 dry-run）'

    def add_arguments(self, parser):
        parser.add_argument(
            '--heartbeat-timeout', type=int, default=30,
            help='running 无心跳超时（分钟），默认 30',
        )
        parser.add_argument(
            '--pending-timeout', type=int, default=60,
            help='pending 未被领取超时（分钟），默认 60',
        )
        parser.add_argument(
            '--cancel-timeout', type=int, default=2,
            help='已请求取消但 worker 未消费标志的短回收阈值（分钟），默认 2',
        )
        parser.add_argument(
            '--module', default='all',
            help='perf / security / pipeline / all（默认 all）',
        )
        parser.add_argument(
            '--yes', action='store_true',
            help='真正落库。不加则只打印清单（dry-run）',
        )

    # ------------------------------------------------------------------ #

    def handle(self, *args, **options):
        hb_min = options['heartbeat_timeout']
        pend_min = options['pending_timeout']
        cancel_min = options['cancel_timeout']
        if hb_min < 0 or pend_min < 0 or cancel_min < 0:
            raise CommandError('超时阈值不能为负数')
        do_write = options['yes']
        modules = self._resolve_modules(options['module'])

        now = timezone.now()
        hb_cutoff = now - timedelta(minutes=hb_min)
        pend_cutoff = now - timedelta(minutes=pend_min)
        cancel_cutoff = now - timedelta(minutes=cancel_min)

        self.stdout.write(
            f'模式 = {"落库（--yes）" if do_write else "dry-run（未加 --yes，不会改任何记录）"}'
            f' | running 心跳超时 {hb_min} 分钟 | pending 超时 {pend_min} 分钟'
            f' | 已取消未消费超时 {cancel_min} 分钟'
        )
        self.stdout.write('=' * 72)

        total = 0
        for module in modules:
            app_label, model_name, ws_module, display = MODULE_CONFIG[module]
            model = django_apps.get_model(app_label, model_name)
            running = getattr(model, 'STATUS_RUNNING', 'running')
            pending = getattr(model, 'STATUS_PENDING', 'pending')
            failed = getattr(model, 'STATUS_FAILED', 'failed')

            self.stdout.write(f'\n### {module}（{display}）')

            # 流水线有 6 个运行中状态，故 running 允许是元组；perf/security 是单值。
            running_q = (
                Q(status__in=list(running))
                if isinstance(running, (list, tuple, set)) else Q(status=running)
            )
            # 完成时间字段名各模型不同（perf/security: finished_at，pipeline: completed_at）
            fin_field = 'completed_at' if hasattr(model, 'completed_at') else 'finished_at'

            # 是否支持 artifacts.cancel_requested 判据（perf/security/pipeline 都有 artifacts 字段）
            has_artifacts = hasattr(model, 'artifacts')

            # 0) 已请求取消但 worker 未消费标志（短阈值，优先于普通心跳超时）。
            #    典型场景：用户点强制终止后立刻重启服务，worker 连同任务被杀，
            #    cancel_requested 成孤儿，状态永远卡在运行中。
            #    用 short cutoff 判死，并让下面的普通判据 exclude 掉它们，归因更准确。
            cancelled_stale = model.objects.none()
            if has_artifacts:
                cancelled_stale = model.objects.filter(
                    running_q,
                    artifacts__cancel_requested=True,
                    last_heartbeat__isnull=False,
                    last_heartbeat__lt=cancel_cutoff,
                )

            # 1) running 且有心跳但已过期（排除已取消的，归因交给上面的短阈值判据）
            stale = model.objects.filter(
                running_q, last_heartbeat__isnull=False, last_heartbeat__lt=hb_cutoff,
            ).exclude(id__in=cancelled_stale.values('id'))
            # 2) running 且从未有过心跳（心跳功能上线前的存量，或进程死在写第一次心跳之前）
            never = model.objects.filter(running_q, last_heartbeat__isnull=True).filter(
                Q(started_at__lt=hb_cutoff)
                | Q(started_at__isnull=True, created_at__lt=hb_cutoff)
            )
            # 3) pending 长期未被 worker 领取
            ts_field = PENDING_TIMESTAMP.get(module, 'created_at')
            if ts_field == 'created_at':
                stuck = model.objects.filter(status=pending, created_at__lt=pend_cutoff)
            else:
                # 有专用时间戳（心跳）：优先看心跳，心跳为空的存量回退到 created_at
                stuck = model.objects.filter(status=pending).filter(
                    Q(**{f'{ts_field}__lt': pend_cutoff})
                    | Q(**{f'{ts_field}__isnull': True}, created_at__lt=pend_cutoff)
                )

            n_cancelled = self._handle(
                model, cancelled_stale, failed, ws_module, display,
                f'用户已请求终止 {cancel_min} 分钟，但 worker 未消费取消标志'
                '（可能已重启/崩溃），自动收口',
                '已取消未消费', do_write, now, fin_field,
                pop_artifact_keys=('cancel_requested', 'cancelled_at'),
            )
            n_stale = self._handle(
                model, stale, failed, ws_module, display,
                f'任务疑似已中断：超过 {hb_min} 分钟无心跳',
                '无心跳(已过期)', do_write, now, fin_field,
            )
            n_never = self._handle(
                model, never, failed, ws_module, display,
                f'任务疑似已中断：启动后 {hb_min} 分钟无任何心跳',
                '无心跳(从未写入)', do_write, now, fin_field,
            )
            n_stuck = self._handle(
                model, stuck, failed, ws_module, display,
                '任务从未被 worker 领取：请检查 worker 是否启动'
                + PENDING_HINTS.get(module, ''),
                'pending 未被领取', do_write, now, fin_field,
            )

            if not (n_cancelled or n_stale or n_never or n_stuck):
                self.stdout.write('  无僵尸任务')
            total += n_cancelled + n_stale + n_never + n_stuck

        self.stdout.write('\n' + '=' * 72)
        verb = '已改判' if do_write else '待改判（dry-run）'
        self.stdout.write(self.style.SUCCESS(f'{verb}：{total} 条'))
        if not do_write and total:
            self.stdout.write(self.style.WARNING(
                '以上仅为清单。确认无误后重新执行并加 --yes 才会真正落库。'
            ))

    # ------------------------------------------------------------------ #

    def _resolve_modules(self, raw: str):
        key = (raw or 'all').strip().lower()
        if key == 'all':
            return list(MODULE_CONFIG.keys())
        if key not in MODULE_CONFIG:
            raise CommandError(f'未知模块 {raw!r}，可选：{", ".join(MODULE_CONFIG)} / all')
        return [key]

    def _handle(self, model, qs, failed_status, ws_module, display, message, label,
                do_write, now, fin_field='finished_at', pop_artifact_keys=()) -> int:
        """处理一批到期记录，返回条数。

        pop_artifact_keys: 写库前从 artifacts 里清掉的键（如已消费的取消标志），
        避免残留标志在重跑时再次干扰。
        """
        rows = list(qs)
        if not rows:
            return 0

        for run in rows:
            if do_write:
                kwargs = {'status': failed_status, 'error_message': message, fin_field: now}
                # 流水线额外落 current_stage / artifacts.failed_stage，
                # 让详情页步骤条能定位到卡死的那个阶段（前端读 failed_stage）
                if hasattr(model, 'current_stage'):
                    kwargs['current_stage'] = '已中断（自动回收）'
                if hasattr(model, 'artifacts'):
                    arts = dict(run.artifacts or {})
                    for key in pop_artifact_keys:
                        arts.pop(key, None)
                    arts['failed_stage'] = run.status
                    arts['reaped_by'] = 'mark_zombie_runs'
                    kwargs['artifacts'] = arts
                model.objects.filter(id=run.id).update(**kwargs)
                self._push(ws_module, run.id, failed_status)
                self.stdout.write(self.style.SUCCESS(
                    f'  ✓ [{label}] {display} #{run.id} → failed'
                ))
            else:
                self.stdout.write(self.style.WARNING(
                    f'  → [待改判·{label}] {display} #{run.id} '
                    f'(created={self._fmt(getattr(run, "created_at", None))}, '
                    f'heartbeat={self._fmt(getattr(run, "last_heartbeat", None))})'
                ))

        try:
            from django.db import connection
            connection.close()
        except Exception:  # noqa: BLE001
            pass
        return len(rows)

    @staticmethod
    def _push(ws_module: str, run_id: int, status: str) -> None:
        """推 WS 让前端即时刷新。失败只记日志，不影响判定结果。"""
        try:
            from apps.core.ws_protocol import push_status
            push_status(ws_module, run_id, status)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _fmt(dt) -> str:
        return dt.strftime('%Y-%m-%d %H:%M') if dt else 'null'
