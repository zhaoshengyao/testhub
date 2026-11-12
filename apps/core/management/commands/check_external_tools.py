"""
检查三模块依赖的外部工具是否可用。

用途
----
- 前端"工具健康"面板消费（``--json``）；
- 部署/升级后的人工自检；
- 排查"扫描跑出来是空的"这类问题 —— 多数情况是工具没找到或版本不对。

用法::

    python manage.py check_external_tools
    python manage.py check_external_tools --json
    python manage.py check_external_tools --no-probe        # 跳过版本探测，快速看路径
    python manage.py check_external_tools --check-longrun   # 同时检查 longrun worker 是否存活

设计约定
--------
- **缺失不视为命令失败**：工具缺失时命令仍以 0 退出（除非 --strict），
  因为"前端 SCA 未启用"是合法的降级状态，不该让 CI 红掉。
- 版本探测失败不算不可用（探测只是增强信息）。
"""

import json

from django.core.management.base import BaseCommand, CommandError

from apps.core.tool_registry import resolve_all


class Command(BaseCommand):
    help = '检查性能 / 安全扫描 / MQTT 三模块依赖的外部工具是否可用'

    def add_arguments(self, parser):
        parser.add_argument('--json', action='store_true', dest='as_json',
                            help='以 JSON 输出（供前端工具健康面板消费）')
        parser.add_argument('--no-probe', action='store_true',
                            help='跳过版本探测，只检查路径是否存在')
        parser.add_argument('--strict', action='store_true',
                            help='有核心工具缺失时以非零码退出（CI 用）')
        parser.add_argument('--check-longrun', action='store_true',
                            help='同时检查 longrun 队列的 Celery worker 是否存活（R14 静默堆积）')
        parser.add_argument('--check-scheduler', action='store_true',
                            help='同时检查 run_all_scheduled_tasks 调度器是否在跑（维护作业依赖它）')

    def handle(self, *args, **options):
        probe = not options['no_probe']
        tools = resolve_all(probe=probe)

        longrun_status = None
        if options['check_longrun']:
            longrun_status = self._check_longrun_worker()

        scheduler_status = None
        if options['check_scheduler']:
            scheduler_status = self._check_scheduler()

        if options['as_json']:
            payload = {
                'tools': {name: info.to_dict() for name, info in tools.items()},
                'summary': self._summary(tools),
            }
            if longrun_status is not None:
                payload['longrun_worker'] = longrun_status
            if scheduler_status is not None:
                payload['scheduler'] = scheduler_status
            self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            self._print_table(tools, probe)
            if longrun_status is not None:
                self._print_longrun(longrun_status)
            if scheduler_status is not None:
                self._print_scheduler(scheduler_status)

        missing = self._missing_required(tools)
        if missing:
            msg = '核心工具缺失: ' + ', '.join(missing)
            if options['strict']:
                raise CommandError(msg)
            self.stdout.write(self.style.WARNING('⚠ ' + msg + '（相关能力将降级为"未启用"）'))
        elif not options['as_json']:
            self.stdout.write(self.style.SUCCESS('✓ 所有核心工具可用'))

    # ---------------- 内部 ---------------- #

    @staticmethod
    def _summary(tools) -> dict:
        return {
            'total': len(tools),
            'available': sum(1 for t in tools.values() if t.available),
            'missing_required': [n for n, t in tools.items() if t.required and not t.available],
            'missing_optional': [n for n, t in tools.items() if not t.required and not t.available],
        }

    @staticmethod
    def _missing_required(tools) -> list:
        return [n for n, t in tools.items() if t.required and not t.available]

    def _print_table(self, tools, probe: bool) -> None:
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING('外部工具检查结果'))
        self.stdout.write('-' * 96)
        header = f'{"工具":<26}{"状态":<10}{"版本":<14}{"来源":<14}{"路径"}'
        self.stdout.write(header)
        self.stdout.write('-' * 96)
        for name, info in tools.items():
            status = '可用' if info.available else '缺失'
            status_text = self.style.SUCCESS(status) if info.available else self.style.ERROR(status)
            version = info.version or ('未探测' if not probe else '-')
            self.stdout.write(
                f'{info.display[:24]:<26}{status:<10}{version:<14}{info.resolved_by:<14}{info.path or "-"}'
            )
            if info.error:
                self.stdout.write(f'    └─ {self.style.WARNING(info.error)}')
            if info.notes:
                self.stdout.write(f'    └─ 备注: {info.notes}')
        self.stdout.write('-' * 96)

    def _print_longrun(self, status: dict) -> None:
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING('longrun 队列 worker'))
        if status['alive']:
            self.stdout.write(self.style.SUCCESS(
                f'✓ 存活：{len(status["workers"])} 个 worker 正在消费 longrun'))
            for w in status['workers']:
                self.stdout.write(f'    - {w}')
            others = [w for w in status.get('all_workers', []) if w not in status['workers']]
            if others:
                self.stdout.write(f'    （其他队列的 worker: {", ".join(others)}）')
        else:
            self.stdout.write(self.style.ERROR('✗ 未检测到消费 longrun 队列的 worker'))
            self.stdout.write('  后果：压测 / 安全扫描任务会进入 Redis 但永不执行，'
                              '前端一直显示"等待中"且不报错（R14 静默堆积）')
            if status.get('error'):
                self.stdout.write(f'  检查失败原因: {status["error"]}')

    def _print_scheduler(self, status: dict) -> None:
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING('定时任务调度器'))
        if status['alive']:
            self.stdout.write(self.style.SUCCESS(
                f'✓ 存活：最近心跳 {status["last_seen"]}'))
            jobs = status.get('jobs') or {}
            if jobs:
                for name, ts in jobs.items():
                    self.stdout.write(f'    - {name}: 上次执行 {ts}')
            else:
                self.stdout.write('    （维护作业尚未执行过）')
        else:
            self.stdout.write(self.style.ERROR('✗ 未检测到调度器心跳'))
            self.stdout.write('  后果：API/UI/APP 定时任务、产物清理、僵尸任务判定'
                              '都不会执行，且不会报错')
            if status.get('error'):
                self.stdout.write(f'  检查失败原因: {status["error"]}')
            self.stdout.write('  启动方式: start_dev.bat（内含 manage.py run_all_scheduled_tasks）')

    @staticmethod
    def _check_scheduler(stale_after: float = 180.0) -> dict:
        """检查 ``run_all_scheduled_tasks`` 调度器是否在跑。

        调度器没起来时，维护作业（产物清理 / 僵尸判定）与各模块定时任务
        都不会执行**且不报错** —— 与 R14 的静默堆积是同一类问题，
        所以必须能被反向检测出来。

        :param stale_after: 超过多少秒无心跳视为未运行（调度循环间隔 60s，留 3 倍余量）
        """
        from django.utils import timezone
        from apps.core import scheduler_state as sched

        state = sched.load()
        last = sched.scheduler_last_seen()
        jobs = state.get('jobs') or {}
        if last is None:
            return {
                'alive': False, 'last_seen': None, 'jobs': jobs,
                'error': '从未检测到调度器心跳（manage.py run_all_scheduled_tasks 未启动）',
            }
        age = (timezone.now() - last).total_seconds()
        alive = age <= stale_after
        return {
            'alive': alive,
            'last_seen': last.isoformat(),
            'age_seconds': round(age, 1),
            'jobs': jobs,
            'error': '' if alive else f'调度器已 {int(age)} 秒无心跳（阈值 {int(stale_after)} 秒）',
        }

    @staticmethod
    def _check_longrun_worker(timeout: float = 8.0) -> dict:
        """检查是否有 worker 在消费 longrun 队列。

        用 ``celery inspect active_queues`` —— worker 没起来时会超时返回空，
        这正是要暴露的"静默堆积"风险（R14）。
        """
        import subprocess
        import sys

        try:
            proc = subprocess.run(
                [sys.executable, '-m', 'celery', '-A', 'backend', 'inspect', 'active_queues',
                 '--timeout', str(timeout)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout + 5,
                creationflags=0x08000000 if __import__('os').name == 'nt' else 0,
            )
            text = (proc.stdout or b'').decode('utf-8', errors='replace')
        except Exception as exc:  # noqa: BLE001
            return {'alive': False, 'workers': [], 'error': str(exc)}

        # 输出形如：
        #   ->  celery@ZW-Test: OK
        #       * {'name': 'celery', ...}
        #   ->  longrun@dev: OK
        #       * {'name': 'longrun', ...}
        # 必须**按块归属**判断：只看整段文本里有没有 longrun 会把默认队列的 worker 也算进去。
        blocks: dict = {}
        current = None
        for line in text.splitlines():
            s = line.strip()
            if s.startswith('->'):
                current = s[2:].split(':')[0].strip()
                blocks.setdefault(current, '')
            elif current:
                blocks[current] += s

        longrun_workers = [name for name, body in blocks.items() if "'longrun'" in body]
        alive = bool(longrun_workers)
        return {
            'alive': alive,
            'workers': longrun_workers,
            'all_workers': list(blocks.keys()),
            'error': '' if alive else '未发现消费 longrun 队列的 worker',
        }
