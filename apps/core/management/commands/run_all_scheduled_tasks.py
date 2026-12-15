from django.core.management.base import BaseCommand
from django.utils import timezone
import io
import time
import logging
import sys

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = '运行所有模块的定时任务调度器（API测试 + UI自动化 + APP自动化）'

    def add_arguments(self, parser):
        parser.add_argument(
            '--interval',
            type=int,
            default=60,
            help='检查间隔（秒），默认60秒'
        )
        parser.add_argument(
            '--once',
            action='store_true',
            help='只执行一次检查，不循环'
        )

    def handle(self, *args, **options):
        interval = options['interval']
        run_once = options['once']

        self.stdout.write(self.style.SUCCESS(f"{'='*60}"))
        self.stdout.write(self.style.SUCCESS("启动统一定时任务调度器"))
        self.stdout.write(self.style.SUCCESS(f"检查间隔: {interval}秒"))
        self.stdout.write(self.style.SUCCESS(f"调度模块: API测试 + UI自动化 + APP自动化 + 性能测试 + 长任务维护"))
        self.stdout.write(self.style.SUCCESS(f"{'='*60}"))

        while True:
            try:
                now = timezone.now()
                # 调度器心跳：供 check_external_tools --check-scheduler 反向发现
                # 「调度器根本没起来」——那是与 R14/R15 同类的静默失败
                from apps.core import scheduler_state as sched
                sched.mark_scheduler_alive(now)

                self.stdout.write(f"\n[{now.strftime('%Y-%m-%d %H:%M:%S')}] 开始检查任务...")

                # 调度 API 测试模块的定时任务
                api_count = self.schedule_api_tasks()

                # 调度 UI 自动化模块的定时任务
                ui_count = self.schedule_ui_tasks()

                # 调度 APP 自动化模块的定时任务
                app_count = self.schedule_app_tasks()

                # 调度性能测试模块的定时任务（P4-a）
                perf_count = self.schedule_perf_tasks()

                # 调度自动化编排的定时重跑（WP7）
                flow_count = self.schedule_flow_tasks()

                # 长任务维护作业（R9 产物清理 / R15 僵尸判定）
                maint_count = self.run_maintenance()

                total_count = api_count + ui_count + app_count + perf_count + flow_count + maint_count
                if total_count > 0:
                    self.stdout.write(self.style.SUCCESS(f"✓ 本次调度执行了 {total_count} 个任务 (API: {api_count}, UI: {ui_count}, APP: {app_count}, 性能: {perf_count}, 编排: {flow_count}, 维护: {maint_count})"))
                else:
                    self.stdout.write("  没有需要执行的任务")

                if run_once:
                    self.stdout.write(self.style.WARNING("单次执行模式，调度器退出"))
                    break

                self.stdout.write(f"等待 {interval} 秒后进行下一次检查...")
                time.sleep(interval)

            except KeyboardInterrupt:
                self.stdout.write(self.style.WARNING("\n\n调度器已停止"))
                break
            except Exception as e:
                logger.error(f"调度器运行出错: {e}", exc_info=True)
                self.stdout.write(self.style.ERROR(f"调度器运行出错: {e}"))
                if run_once:
                    break
                self.stdout.write(f"等待 {interval} 秒后重试...")
                time.sleep(interval)

    # ------------------------------------------------------------------ #
    # 长任务维护作业（R9 / R15）
    # ------------------------------------------------------------------ #

    def run_maintenance(self):
        """清理过期产物 + 判定僵尸任务。

        节流靠 ``apps.core.scheduler_state``（文件型），**不依赖 Celery Beat** ——
        本项目 ``CELERY_BEAT_SCHEDULE`` 无人读取、beat 进程也没起来（见 2026-09-14 记录），
        所以新增的定时任务必须挂在这个主循环里。

        ⚠️ 产物清理默认**关闭**：删除文件属危险操作，需在 settings 里显式打开
           ``CLEANUP_TASK_RUNS_ENABLED=True``。僵尸判定默认开启（只改状态不改数据，
           且判据保守：30 分钟无心跳 / 60 分钟未被领取）。

        ⚠️ Finding 观测行裁剪（C6）是**另一个默认关闭的开关**
           （``CLEANUP_FINDINGS_ENABLED``）—— 它删的是 DB 行，不搭在产物清理开关上，
           否则"打开磁盘清理"会连带开始删数据库记录。
        """
        from django.conf import settings
        from apps.core import scheduler_state as sched

        ran = 0

        if getattr(settings, 'MARK_ZOMBIE_RUNS_ENABLED', True) and sched.job_due(
            'mark_zombie_runs', sched.ZOMBIE_INTERVAL
        ):
            ran += self._call_job(
                '僵尸任务判定', 'mark_zombie_runs', ['--yes'], 'mark_zombie_runs'
            )

        if getattr(settings, 'CLEANUP_TASK_RUNS_ENABLED', False) and sched.job_due(
            'cleanup_task_runs', sched.CLEANUP_INTERVAL
        ):
            days = str(getattr(settings, 'CLEANUP_TASK_RUNS_DAYS', 30))
            ran += self._call_job(
                '过期产物清理', 'cleanup_task_runs', ['--yes', '--days', days],
                'cleanup_task_runs',
            )

        if getattr(settings, 'CLEANUP_FINDINGS_ENABLED', False) and sched.job_due(
            'cleanup_findings', sched.CLEANUP_INTERVAL
        ):
            keep = str(getattr(settings, 'CLEANUP_FINDINGS_KEEP_OBSERVATIONS', 5))
            ran += self._call_job(
                '漏洞观测行裁剪', 'cleanup_task_runs',
                ['--yes', '--findings', '--keep-observations', keep],
                'cleanup_findings',
            )

        return ran

    def _call_job(self, label, command, args, job_key) -> int:
        """跑一个维护命令，输出收进日志（避免刷屏），返回 1/0。"""
        from django.core.management import call_command
        from apps.core import scheduler_state as sched

        buf = io.StringIO()
        ok = False
        try:
            call_command(command, *args, stdout=buf, stderr=buf)
            ok = True
        except Exception as exc:  # noqa: BLE001
            logger.error('维护作业 %s 执行失败: %s', label, exc, exc_info=True)
            self.stdout.write(self.style.ERROR(f"  [{label}] 执行失败: {exc}"))
        finally:
            sched.mark_job_ran(job_key)

        lines = [ln for ln in (buf.getvalue() or '').splitlines() if ln.strip()]
        summary = lines[-1] if lines else '(无输出)'
        if ok:
            self.stdout.write(self.style.SUCCESS(f"  [{label}] {summary}"))
            logger.info('维护作业 %s 完成: %s', label, summary)
        return 1 if ok else 0

    def schedule_api_tasks(self):
        """调度 API 测试模块的定时任务"""
        try:
            from apps.api_testing.models import ScheduledTask
            from apps.api_testing.views import ScheduledTaskViewSet

            # 获取所有活跃的定时任务
            active_tasks = ScheduledTask.objects.filter(status='ACTIVE')
            executed_count = 0

            # 显示所有活跃任务的调试信息
            if active_tasks.exists():
                now = timezone.now()
                self.stdout.write(f"  [API] 活跃任务数: {active_tasks.count()}")
                for task in active_tasks:
                    if task.next_run_time:
                        time_diff = (task.next_run_time - now).total_seconds()
                        if time_diff > 0:
                            self.stdout.write(f"        - {task.name}: 距下次执行还有 {int(time_diff)} 秒")
                        else:
                            self.stdout.write(f"        - {task.name}: 应该立即执行！")
                    else:
                        self.stdout.write(f"        - {task.name}: 未设置下次执行时间")

            for task in active_tasks:
                if task.should_run_now():
                    self.stdout.write(f"  [API] 执行任务: {task.name}")
                    self.stdout.write(f"       类型: {task.get_task_type_display() if hasattr(task, 'get_task_type_display') else task.task_type}, 触发方式: {task.get_trigger_type_display() if hasattr(task, 'get_trigger_type_display') else task.trigger_type}")
                    try:
                        # 创建执行日志
                        from apps.api_testing.models import TaskExecutionLog
                        execution_log = TaskExecutionLog.objects.create(
                            task=task,
                            status='PENDING'
                        )

                        # 调用任务执行方法
                        view = ScheduledTaskViewSet()
                        view._execute_task_async(task, execution_log)

                        executed_count += 1
                        self.stdout.write(self.style.SUCCESS(f"    ✓ 任务 {task.name} 已启动"))

                    except Exception as e:
                        logger.error(f"执行API任务 {task.name} 时出错: {e}", exc_info=True)
                        self.stdout.write(self.style.ERROR(f"    ✗ 任务 {task.name} 执行失败: {e}"))

            return executed_count

        except Exception as e:
            logger.error(f"调度API任务时出错: {e}", exc_info=True)
            self.stdout.write(self.style.ERROR(f"[API] 调度失败: {e}"))
            return 0

    def schedule_ui_tasks(self):
        """调度 UI 自动化模块的定时任务"""
        try:
            from apps.ui_automation.models import UiScheduledTask

            # 获取所有活跃的定时任务
            active_tasks = UiScheduledTask.objects.filter(status='ACTIVE')
            executed_count = 0

            # 显示所有活跃任务的调试信息
            if active_tasks.exists():
                now = timezone.now()
                self.stdout.write(f"  [UI]  活跃任务数: {active_tasks.count()}")
                for task in active_tasks:
                    if task.next_run_time:
                        time_diff = (task.next_run_time - now).total_seconds()
                        if time_diff > 0:
                            self.stdout.write(f"        - {task.name}: 距下次执行还有 {int(time_diff)} 秒")
                        else:
                            self.stdout.write(f"        - {task.name}: 应该立即执行！")
                    else:
                        self.stdout.write(f"        - {task.name}: 未设置下次执行时间")

            for task in active_tasks:
                if task.should_run_now():
                    self.stdout.write(f"  [UI]  执行任务: {task.name}")
                    self.stdout.write(f"       类型: {task.get_task_type_display()}, 触发方式: {task.get_trigger_type_display()}")
                    try:
                        # 更新任务执行时间和次数
                        task.last_run_time = timezone.now()
                        task.total_runs += 1
                        # 先保存，确保last_run_time被更新
                        task.save()

                        # 根据任务类型执行不同的逻辑
                        if task.task_type == 'TEST_SUITE':
                            # 执行测试套件
                            if not task.test_suite:
                                self.stdout.write(self.style.ERROR(f"    ✗ 任务 {task.name} 未配置测试套件"))
                                # 即使失败也要重新计算下次运行时间
                                task.refresh_from_db()
                                task.next_run_time = task.calculate_next_run()
                                task.save()
                                continue

                            test_suite = task.test_suite
                            test_case_count = test_suite.suite_test_cases.count()

                            if test_case_count == 0:
                                self.stdout.write(self.style.ERROR(f"    ✗ 任务 {task.name} 的测试套件没有用例"))
                                # 即使失败也要重新计算下次运行时间
                                task.refresh_from_db()
                                task.next_run_time = task.calculate_next_run()
                                task.save()
                                continue

                            # 更新套件执行状态
                            test_suite.execution_status = 'running'
                            test_suite.save()

                            # 在后台线程中执行测试
                            import threading
                            from apps.ui_automation.test_executor import TestExecutor

                            def run_test():
                                try:
                                    executor = TestExecutor(
                                        test_suite=test_suite,
                                        engine=task.engine,
                                        browser=task.browser,
                                        headless=task.headless,
                                        executed_by=task.created_by
                                    )
                                    executor.run()

                                    # 测试完成后，重新加载任务和测试套件
                                    task.refresh_from_db()
                                    # 重新获取最新的测试套件对象
                                    from apps.ui_automation.models import TestSuite
                                    latest_test_suite = TestSuite.objects.get(id=test_suite.id)
                                    
                                    # 获取最新的执行记录，获取执行时长
                                    from apps.ui_automation.models import TestExecution
                                    latest_execution = TestExecution.objects.filter(
                                        test_suite=latest_test_suite
                                    ).order_by('-finished_at').first()
                                    
                                    duration = latest_execution.duration if latest_execution else 0
                                    
                                    # 检查测试套件的执行状态
                                    if latest_test_suite.execution_status == 'passed':
                                        # 所有测试用例都通过
                                        task.successful_runs += 1
                                        task.last_result = {
                                            'status': 'success',
                                            'test_case_count': test_case_count,
                                            'success_count': latest_test_suite.passed_count,
                                            'failed_count': latest_test_suite.failed_count,
                                            'duration': duration
                                        }
                                        task.error_message = ''
                                        success = True
                                        logger.info(f"UI定时任务 {task.name} 执行成功")
                                    else:
                                        # 有测试用例失败
                                        task.failed_runs += 1
                                        task.last_result = {
                                            'status': 'failed',
                                            'test_case_count': test_case_count,
                                            'success_count': latest_test_suite.passed_count,
                                            'failed_count': latest_test_suite.failed_count,
                                            'duration': duration
                                        }
                                        task.error_message = f"测试套件执行失败，{latest_test_suite.failed_count}个测试用例失败"
                                        success = False
                                        logger.warning(f"UI定时任务 {task.name} 执行失败: {latest_test_suite.failed_count}个测试用例失败")
                                    
                                    # 重新计算下次运行时间
                                    task.next_run_time = task.calculate_next_run()
                                    task.save()

                                    # 发送通知
                                    if success:
                                        logger.info("       === 开始检查发送成功通知 ===")
                                    else:
                                        logger.info("       === 开始检查发送失败通知 ===")
                                        
                                    notification_setting = None
                                    if hasattr(task, 'notification_settings'):
                                        try:
                                            notification_setting = task.notification_settings.first()
                                            logger.info(f"       获取到通知设置: {notification_setting}")
                                            if notification_setting:
                                                if success:
                                                    logger.info(f"       通知设置详情 - ID: {notification_setting.id}, 是否启用: {notification_setting.is_enabled}, 成功通知: {notification_setting.notify_on_success}")
                                                else:
                                                    logger.info(f"       通知设置详情 - ID: {notification_setting.id}, 是否启用: {notification_setting.is_enabled}, 失败通知: {notification_setting.notify_on_failure}")
                                            else:
                                                logger.info("       没有找到通知设置")
                                        except Exception as e:
                                            logger.error(f"       获取任务通知设置时出错: {e}")
                                            import traceback
                                            traceback.print_exc()
                                    else:
                                        logger.info("       任务没有notification_settings属性")

                                    if notification_setting and notification_setting.is_enabled:
                                        logger.info("       通知设置已启用，准备发送通知")
                                        if success and notification_setting.notify_on_success:
                                            logger.info("       调用 _send_task_notification 方法发送成功通知")
                                            try:
                                                from apps.ui_automation.views import UiScheduledTaskViewSet
                                                viewset = UiScheduledTaskViewSet()
                                                viewset._send_task_notification(task, success=True)
                                                logger.info("       ✓ 成功通知已发送")
                                            except Exception as e:
                                                logger.error(f"       ✗ 发送UI定时任务 {task.name} 成功通知失败: {e}")
                                        elif not success and notification_setting.notify_on_failure:
                                            logger.info("       调用 _send_task_notification 方法发送失败通知")
                                            try:
                                                from apps.ui_automation.views import UiScheduledTaskViewSet
                                                viewset = UiScheduledTaskViewSet()
                                                viewset._send_task_notification(task, success=False)
                                                logger.info("       ✓ 失败通知已发送")
                                            except Exception as e:
                                                logger.error(f"       ✗ 发送UI定时任务 {task.name} 失败通知失败: {e}")
                                        else:
                                            if success:
                                                logger.info("       通知设置中未启用成功通知")
                                            else:
                                                logger.info("       通知设置中未启用失败通知")
                                    else:
                                        logger.info("       通知设置未启用或不存在，跳过通知")
                                    
                                    if success:
                                        logger.info("       === 结束检查发送成功通知 ===")
                                    else:
                                        logger.info("       === 结束检查发送失败通知 ===")

                                except Exception as e:
                                    logger.error(f"UI定时任务 {task.name} 执行失败: {e}", exc_info=True)
                                    task.refresh_from_db()
                                    task.failed_runs += 1
                                    task.error_message = str(e)
                                    task.last_result = {
                                        'status': 'failed',
                                        'error': str(e)
                                    }
                                    # 即使失败也要重新计算下次运行时间
                                    task.next_run_time = task.calculate_next_run()
                                    task.save()

                                    # 发送失败通知
                                    logger.info("       === 开始检查发送失败通知 ===")
                                    notification_setting = None
                                    if hasattr(task, 'notification_settings'):
                                        try:
                                            notification_setting = task.notification_settings.first()
                                            logger.info(f"       获取到通知设置（失败情况）: {notification_setting}")
                                            if notification_setting:
                                                logger.info(f"       通知设置详情（失败情况） - ID: {notification_setting.id}, 是否启用: {notification_setting.is_enabled}, 失败通知: {notification_setting.notify_on_failure}")
                                            else:
                                                logger.info("       没有找到通知设置（失败情况）")
                                        except Exception as notify_error:
                                            logger.error(f"       获取任务通知设置时出错（失败情况）: {notify_error}")
                                            import traceback
                                            traceback.print_exc()
                                    else:
                                        logger.info("       任务没有notification_settings属性（失败情况）")

                                    if notification_setting and notification_setting.is_enabled:
                                        logger.info("       通知设置已启用，准备发送失败通知")
                                        if notification_setting.notify_on_failure:
                                            logger.info("       调用 _send_task_notification 方法发送失败通知")
                                            try:
                                                from apps.ui_automation.views import UiScheduledTaskViewSet
                                                viewset = UiScheduledTaskViewSet()
                                                viewset._send_task_notification(task, success=False)
                                                logger.info("       ✓ 失败通知已发送")
                                            except Exception as notify_error:
                                                logger.error(f"       ✗ 发送UI定时任务 {task.name} 失败通知失败: {notify_error}")
                                        else:
                                            logger.info("       通知设置中未启用失败通知")
                                    else:
                                        logger.info("       通知设置未启用或不存在，跳过失败通知")
                                    logger.info("       === 结束检查发送失败通知 ===")

                            thread = threading.Thread(target=run_test, daemon=True)
                            thread.start()

                        elif task.task_type == 'TEST_CASE':
                            # 执行单个或多个测试用例
                            if not task.test_cases:
                                self.stdout.write(self.style.ERROR(f"    ✗ 任务 {task.name} 未配置测试用例"))
                                # 即使失败也要重新计算下次运行时间
                                task.refresh_from_db()
                                task.next_run_time = task.calculate_next_run()
                                task.save()
                                continue

                            # 获取测试用例
                            from apps.ui_automation.models import TestCase as UiTestCase
                            test_cases_list = UiTestCase.objects.filter(id__in=task.test_cases)

                            if not test_cases_list.exists():
                                self.stdout.write(self.style.ERROR(f"    ✗ 任务 {task.name} 的测试用例不存在"))
                                # 即使失败也要重新计算下次运行时间
                                task.refresh_from_db()
                                task.next_run_time = task.calculate_next_run()
                                task.save()
                                continue

                            test_case_count = test_cases_list.count()
                            self.stdout.write(f"    准备执行 {test_case_count} 个测试用例")

                            # 为每个测试用例创建一个临时的测试套件来执行
                            import threading
                            from apps.ui_automation.models import TestSuite
                            from apps.ui_automation.test_executor import TestExecutor

                            def run_test_cases():
                                success_count = 0
                                failed_count = 0
                                results = []

                                for test_case in test_cases_list:
                                    temp_suite = None
                                    try:
                                        # 创建临时测试套件
                                        temp_suite = TestSuite.objects.create(
                                            project=task.project,
                                            name=f"[临时] {test_case.name}"
                                        )

                                        # 添加测试用例到临时套件
                                        temp_suite.test_cases.add(test_case)

                                        # 更新套件执行状态
                                        temp_suite.execution_status = 'running'
                                        temp_suite.save()

                                        # 使用 TestExecutor 执行
                                        executor = TestExecutor(
                                            test_suite=temp_suite,
                                            engine=task.engine,
                                            browser=task.browser,
                                            headless=task.headless,
                                            executed_by=task.created_by
                                        )
                                        executor.run()

                                        # 检查执行结果
                                        temp_suite.refresh_from_db()
                                        suite_executions = temp_suite.executions.all()

                                        if suite_executions.exists():
                                            last_execution = suite_executions.first()

                                            if last_execution.status == 'SUCCESS':
                                                success_count += 1
                                                results.append({
                                                    'case_id': test_case.id,
                                                    'case_name': test_case.name,
                                                    'status': 'success'
                                                })
                                            else:
                                                failed_count += 1
                                                results.append({
                                                    'case_id': test_case.id,
                                                    'case_name': test_case.name,
                                                    'status': 'failed',
                                                    'error': last_execution.error_message
                                                })

                                    except Exception as e:
                                        logger.error(f"执行测试用例 {test_case.name} 失败: {e}")
                                        failed_count += 1
                                        results.append({
                                            'case_id': test_case.id,
                                            'case_name': test_case.name,
                                            'status': 'failed',
                                            'error': str(e)
                                        })
                                    finally:
                                        # 删除临时测试套件
                                        if temp_suite:
                                            temp_suite.delete()

                                # 更新任务执行结果
                                task.refresh_from_db()
                                task.successful_runs += 1
                                task.last_result = {
                                    'status': 'success' if failed_count == 0 else 'partial_success',
                                    'test_case_count': test_case_count,
                                    'success_count': success_count,
                                    'failed_count': failed_count,
                                    'results': results
                                }
                                # 重新计算下次运行时间
                                task.next_run_time = task.calculate_next_run()
                                task.save()

                                logger.info(f"UI定时任务 {task.name} 执行完成: 成功{success_count}, 失败{failed_count}")

                                # 发送通知
                                success = (failed_count == 0)
                                if success:
                                    logger.info("       === 开始检查发送成功通知 ===")
                                else:
                                    logger.info("       === 开始检查发送失败通知 ===")

                                notification_setting = None
                                if hasattr(task, 'notification_settings'):
                                    try:
                                        notification_setting = task.notification_settings.first()
                                        logger.info(f"       获取到通知设置: {notification_setting}")
                                        if notification_setting:
                                            if success:
                                                logger.info(f"       通知设置详情 - ID: {notification_setting.id}, 是否启用: {notification_setting.is_enabled}, 成功通知: {notification_setting.notify_on_success}")
                                            else:
                                                logger.info(f"       通知设置详情 - ID: {notification_setting.id}, 是否启用: {notification_setting.is_enabled}, 失败通知: {notification_setting.notify_on_failure}")
                                        else:
                                            logger.info("       没有找到通知设置")
                                    except Exception as e:
                                        logger.error(f"       获取任务通知设置时出错: {e}")
                                        import traceback
                                        traceback.print_exc()
                                else:
                                    logger.info("       任务没有notification_settings属性")

                                if notification_setting and notification_setting.is_enabled:
                                    logger.info("       通知设置已启用，准备发送通知")
                                    if success and notification_setting.notify_on_success:
                                        logger.info("       调用 _send_task_notification 方法发送成功通知")
                                        try:
                                            from apps.ui_automation.views import UiScheduledTaskViewSet
                                            viewset = UiScheduledTaskViewSet()
                                            viewset._send_task_notification(task, success=True)
                                            logger.info(f"       ✓ 成功通知已发送 (成功:{success_count}, 失败:{failed_count})")
                                        except Exception as e:
                                            logger.error(f"       ✗ 发送UI定时任务 {task.name} 成功通知失败: {e}")
                                    elif not success and notification_setting.notify_on_failure:
                                        logger.info("       调用 _send_task_notification 方法发送失败通知")
                                        try:
                                            from apps.ui_automation.views import UiScheduledTaskViewSet
                                            viewset = UiScheduledTaskViewSet()
                                            viewset._send_task_notification(task, success=False)
                                            logger.info(f"       ✓ 失败通知已发送 (成功:{success_count}, 失败:{failed_count})")
                                        except Exception as e:
                                            logger.error(f"       ✗ 发送UI定时任务 {task.name} 失败通知失败: {e}")
                                    else:
                                        if success:
                                            logger.info("       通知设置中未启用成功通知")
                                        else:
                                            logger.info("       通知设置中未启用失败通知")
                                else:
                                    logger.info("       通知设置未启用或不存在，跳过通知")

                                if success:
                                    logger.info("       === 结束检查发送成功通知 ===")
                                else:
                                    logger.info("       === 结束检查发送失败通知 ===")

                            # 在后台线程中执行
                            thread = threading.Thread(target=run_test_cases, daemon=True)
                            thread.start()

                        executed_count += 1
                        self.stdout.write(self.style.SUCCESS(f"    ✓ 任务 {task.name} 已启动"))

                    except Exception as e:
                        logger.error(f"执行UI任务 {task.name} 时出错: {e}", exc_info=True)
                        self.stdout.write(self.style.ERROR(f"    ✗ 任务 {task.name} 执行失败: {e}"))

            return executed_count

        except Exception as e:
            logger.error(f"调度UI任务时出错: {e}", exc_info=True)
            self.stdout.write(self.style.ERROR(f"[UI] 调度失败: {e}"))
            return 0

    def schedule_app_tasks(self):
        """调度 APP 自动化模块的定时任务"""
        try:
            from apps.app_automation.models import AppScheduledTask, AppTestExecution

            active_tasks = AppScheduledTask.objects.filter(status='ACTIVE')
            executed_count = 0

            if active_tasks.exists():
                now = timezone.now()
                self.stdout.write(f"  [APP] 活跃任务数: {active_tasks.count()}")
                for task in active_tasks:
                    if task.next_run_time:
                        time_diff = (task.next_run_time - now).total_seconds()
                        if time_diff > 0:
                            self.stdout.write(f"        - {task.name}: 距下次执行还有 {int(time_diff)} 秒")
                        else:
                            self.stdout.write(f"        - {task.name}: 应该立即执行！")
                    else:
                        self.stdout.write(f"        - {task.name}: 未设置下次执行时间")

            for task in active_tasks:
                if task.should_run_now():
                    self.stdout.write(f"  [APP] 执行任务: {task.name}")
                    self.stdout.write(f"       类型: {task.get_task_type_display()}, 触发方式: {task.get_trigger_type_display()}")
                    try:
                        # 更新统计
                        task.last_run_time = timezone.now()
                        task.total_runs += 1
                        task.next_run_time = task.calculate_next_run()
                        task.save()

                        device = task.device
                        if not device:
                            self.stdout.write(self.style.ERROR(f"    ✗ 任务 {task.name} 未配置设备"))
                            continue

                        package_name = task.app_package.package_name if task.app_package else ''

                        if task.task_type == 'TEST_SUITE' and task.test_suite:
                            suite_cases = task.test_suite.suite_cases.select_related('test_case').all()
                            if not suite_cases.exists():
                                self.stdout.write(self.style.ERROR(f"    ✗ 套件 {task.test_suite.name} 无用例"))
                                continue

                            executions = []
                            for sc in suite_cases:
                                execution = AppTestExecution.objects.create(
                                    test_case=sc.test_case,
                                    test_suite=task.test_suite,
                                    device=device,
                                    user=task.created_by,
                                    status='pending'
                                )
                                executions.append(execution)

                            task.test_suite.execution_status = 'running'
                            task.test_suite.save(update_fields=['execution_status'])

                            from apps.app_automation.tasks import execute_app_suite_task
                            execute_app_suite_task.delay(
                                suite_id=task.test_suite.id,
                                execution_ids=[e.id for e in executions],
                                package_name=package_name,
                                scheduled_task_id=task.id,
                            )

                        elif task.task_type == 'TEST_CASE' and task.test_case:
                            execution = AppTestExecution.objects.create(
                                test_case=task.test_case,
                                device=device,
                                user=task.created_by,
                                status='pending'
                            )
                            from apps.app_automation.tasks import execute_app_test_task
                            celery_task = execute_app_test_task.delay(
                                execution.id,
                                package_name=package_name,
                                scheduled_task_id=task.id,
                            )
                            execution.task_id = celery_task.id
                            execution.save(update_fields=['task_id'])

                        else:
                            self.stdout.write(self.style.ERROR(f"    ✗ 任务 {task.name} 配置不完整"))
                            continue

                        executed_count += 1
                        self.stdout.write(self.style.SUCCESS(f"    ✓ 任务 {task.name} 已启动"))

                    except Exception as e:
                        logger.error(f"执行APP任务 {task.name} 时出错: {e}", exc_info=True)
                        self.stdout.write(self.style.ERROR(f"    ✗ 任务 {task.name} 执行失败: {e}"))

            return executed_count

        except Exception as e:
            logger.error(f"调度APP任务时出错: {e}", exc_info=True)
            self.stdout.write(self.style.ERROR(f"[APP] 调度失败: {e}"))
            return 0

    def schedule_perf_tasks(self):
        """调度性能测试模块的定时任务（P4-a）。

        四条 MUST（见 ``docs/P4性能调度与基线_实施方案_2026-10-09.md`` §3.2）：

        1. **跳过 ≠ 失败** —— R10 并发占用 / 接口已失效 / 缺环境 → 记 ``skipped_runs``
           + 原因，**不建 run、不算失败**。否则"夜间定时压测"一旦与手工执行撞上，
           就变成一条假失败记录。
        2. **一切都要留痕** —— ``last_result`` / ``error_message`` / 调度日志，不允许静默。
        3. **不碰 Celery** —— 派发走 ``run_perf_test_task``（``CELERY_TASK_ROUTES``
           已路由到 longrun）；调度器本身是独立管理命令进程。
        4. **同 tick 同项目去重（R16）** —— R10 只查 ``status=running``，而刚 ``create``
           的 run 还是 ``pending``（要等 longrun worker 领取才变 running）。于是同一轮
           60s 里同项目的第 2 个任务查不到"执行中"的 run，照样会建出第 2 条。
           故在**本方法内**按项目去重：一个 tick 内每个 project 最多发起一次。

        执行入口统一为 ``perf_testing.runner.launch_perf_run``（与手工执行同一函数），
        所以"什么情况下不能压"的判定只有一份实现。
        """
        try:
            from apps.perf_testing.models import PerfScheduledTask
            from apps.perf_testing.runner import PerfLaunchError, launch_perf_run

            active_tasks = list(
                PerfScheduledTask.objects.filter(status=PerfScheduledTask.STATUS_ACTIVE)
                .select_related('scenario', 'environment', 'created_by')
            )
            if not active_tasks:
                return 0

            now = timezone.now()
            self.stdout.write(f"  [PERF] 活跃任务数: {len(active_tasks)}")
            for task in active_tasks:
                if task.next_run_time:
                    time_diff = (task.next_run_time - now).total_seconds()
                    if time_diff > 0:
                        self.stdout.write(f"        - {task.name}: 距下次执行还有 {int(time_diff)} 秒")
                    else:
                        self.stdout.write(f"        - {task.name}: 应该立即执行！")
                else:
                    self.stdout.write(f"        - {task.name}: 未设置下次执行时间")

            executed_count = 0
            launched_projects = set()   # R16：本 tick 已发起过压测的项目

            for task in active_tasks:
                if not task.should_run_now():
                    continue

                self.stdout.write(f"  [PERF] 执行任务: {task.name}")

                # 先推进 next_run_time 并落库 —— 否则 60s 粒度下会重复触发（R3）
                task.last_run_time = now
                task.total_runs += 1
                task.next_run_time = task.calculate_next_run()
                task.save(update_fields=[
                    'last_run_time', 'total_runs', 'next_run_time', 'updated_at',
                ])

                if task.project_id in launched_projects:
                    # R16：同一轮里同项目已发起过 —— 第二次必然绕过 R10（run 还是 pending）
                    task.skipped_runs += 1
                    task.last_result = {
                        'status': 'skipped',
                        'reason': '同一轮调度中该项目已发起过压测（单项目串行，R10）',
                    }
                    logger.warning('压测定时任务 %s 跳过：同项目本轮已发起', task.name)
                    self.stdout.write(self.style.WARNING(f"    ○ 跳过（同项目本轮已发起）"))
                else:
                    try:
                        run = launch_perf_run(
                            scenario=task.scenario,
                            environment=task.environment,
                            # 原样传 None/'' —— 回落逻辑收在 launch_perf_run 内部，
                            # 避免"调度器回落一次、视图又回落一次"这种双份实现
                            users=task.users,
                            spawn_rate=task.spawn_rate,
                            run_time=task.run_time,
                            trigger_type='scheduled',
                            created_by=task.created_by,
                        )
                    except PerfLaunchError as exc:
                        task.skipped_runs += 1
                        task.last_result = {'status': 'skipped', 'reason': str(exc)}
                        logger.warning('压测定时任务 %s 跳过：%s', task.name, exc)
                        self.stdout.write(self.style.WARNING(f"    ○ 跳过: {exc}"))
                    except Exception as exc:  # noqa: BLE001
                        task.failed_runs += 1
                        task.error_message = str(exc)
                        task.last_result = {'status': 'failed', 'error': str(exc)}
                        logger.error('压测定时任务 %s 发起失败: %s', task.name, exc, exc_info=True)
                        self.stdout.write(self.style.ERROR(f"    ✗ 发起失败: {exc}"))
                    else:
                        task.successful_runs += 1
                        task.error_message = ''
                        task.last_result = {'status': 'launched', 'run_id': run.id}
                        launched_projects.add(task.project_id)
                        executed_count += 1
                        self.stdout.write(self.style.SUCCESS(
                            f"    ✓ 已发起压测 run #{run.id}"))

                # 单次任务跑完即收尾：否则长期挂 ACTIVE 且 next_run_time=None，语义含糊（R14）
                if task.trigger_type == PerfScheduledTask.TRIGGER_ONCE:
                    task.status = PerfScheduledTask.STATUS_COMPLETED

                task.save(update_fields=[
                    'status', 'skipped_runs', 'successful_runs', 'failed_runs',
                    'last_result', 'error_message', 'updated_at',
                ])

            return executed_count

        except Exception as e:
            logger.error(f"调度性能测试任务时出错: {e}", exc_info=True)
            self.stdout.write(self.style.ERROR(f"[PERF] 调度失败: {e}"))
            return 0

    def schedule_flow_tasks(self):
        """调度自动化编排的定时重跑（WP7）。

        触发逻辑收敛在 ``services.run_due_schedules``（统计推进/失败记录都在
        ``AutomationFlowSchedule.mark_triggered``），本方法只负责调用与留痕——
        与 perf 模式同哲学：调度器是哑管道，业务判定只有一份实现。
        """
        try:
            from apps.automation_flow.services import run_due_schedules
            from apps.automation_flow.models import AutomationFlowSchedule

            active = AutomationFlowSchedule.objects.filter(
                status=AutomationFlowSchedule.STATUS_ACTIVE)
            if active.exists():
                now = timezone.now()
                self.stdout.write(f"  [FLOW] 活跃编排调度数: {active.count()}")
                for task in active:
                    if task.next_run_time:
                        time_diff = (task.next_run_time - now).total_seconds()
                        if time_diff > 0:
                            self.stdout.write(
                                f"        - {task.name}: 距下次触发还有 {int(time_diff)} 秒")
                        else:
                            self.stdout.write(f"        - {task.name}: 应该立即触发！")

            launched = run_due_schedules()
            if launched:
                self.stdout.write(self.style.SUCCESS(
                    f"    ✓ 已触发 {len(launched)} 个编排调度"))
            return launched
        except Exception as e:
            logger.error(f"调度编排任务时出错: {e}", exc_info=True)
            self.stdout.write(self.style.ERROR(f"[FLOW] 调度失败: {e}"))
            return 0
