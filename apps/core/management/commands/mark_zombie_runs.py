# -*- coding: utf-8 -*-
"""僵尸任务判定（方案 R15）。

长任务跑在独立 worker 进程里，进程崩溃 / 被强杀 / 机器重启后，DB 里的
``status='running'`` 会**永久卡住**，前端一直显示"执行中"，用户以为还在跑。

本命令把这类"不可能还在跑"的记录改判为 ``failed``，并同步推 WS 让前端即时刷新。

三类判据
--------
=========== ========================================== ==========================
场景        判据                                        处置
=========== ========================================== ==========================
running     ``last_heartbeat`` 早于 now-N 分钟（默认 30）  → failed，文案"疑似已中断"
running     ``last_heartbeat`` 为空（心跳未启用/老数据）   → failed，同上
            且 ``started_at`` 早于 now-N 分钟
pending     ``created_at`` 早于 now-M 分钟（默认 60）     → failed，文案指向 worker 未启动
=========== ========================================== ==========================

⚠️ 默认 **dry-run**，必须显式 ``--yes`` 才落库（与项目「危险操作先确认」铁律一致）。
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
])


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
            '--module', default='all',
            help='perf / security / all（默认 all）',
        )
        parser.add_argument(
            '--yes', action='store_true',
            help='真正落库。不加则只打印清单（dry-run）',
        )

    # ------------------------------------------------------------------ #

    def handle(self, *args, **options):
        hb_min = options['heartbeat_timeout']
        pend_min = options['pending_timeout']
        if hb_min < 0 or pend_min < 0:
            raise CommandError('超时阈值不能为负数')
        do_write = options['yes']
        modules = self._resolve_modules(options['module'])

        now = timezone.now()
        hb_cutoff = now - timedelta(minutes=hb_min)
        pend_cutoff = now - timedelta(minutes=pend_min)

        self.stdout.write(
            f'模式 = {"落库（--yes）" if do_write else "dry-run（未加 --yes，不会改任何记录）"}'
            f' | running 心跳超时 {hb_min} 分钟 | pending 超时 {pend_min} 分钟'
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

            # 1) running 且有心跳但已过期
            stale = model.objects.filter(
                status=running, last_heartbeat__isnull=False, last_heartbeat__lt=hb_cutoff,
            )
            # 2) running 且从未有过心跳（心跳功能上线前的存量，或进程死在写第一次心跳之前）
            never = model.objects.filter(status=running, last_heartbeat__isnull=True).filter(
                Q(started_at__lt=hb_cutoff)
                | Q(started_at__isnull=True, created_at__lt=hb_cutoff)
            )
            # 3) pending 长期未被 worker 领取
            stuck = model.objects.filter(status=pending, created_at__lt=pend_cutoff)

            n_stale = self._handle(
                model, stale, failed, ws_module, display,
                f'任务疑似已中断：超过 {hb_min} 分钟无心跳',
                '无心跳(已过期)', do_write, now,
            )
            n_never = self._handle(
                model, never, failed, ws_module, display,
                f'任务疑似已中断：启动后 {hb_min} 分钟无任何心跳',
                '无心跳(从未写入)', do_write, now,
            )
            n_stuck = self._handle(
                model, stuck, failed, ws_module, display,
                '任务从未被 worker 领取：请检查 longrun worker 是否启动'
                '（manage.py check_external_tools --check-longrun）',
                'pending 未被领取', do_write, now,
            )

            if not (n_stale or n_never or n_stuck):
                self.stdout.write('  无僵尸任务')
            total += n_stale + n_never + n_stuck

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
                do_write, now) -> int:
        """处理一批到期记录，返回条数。"""
        rows = list(qs)
        if not rows:
            return 0

        for run in rows:
            if do_write:
                model.objects.filter(id=run.id).update(
                    status=failed_status, finished_at=now, error_message=message,
                )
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
