# -*- coding: utf-8 -*-
"""UI 套件执行子进程入口（方案 v3 Stage D）。

以 `python -m apps.automation_flow.executors.ui_runner --flow-id X --suite-id N` 启动；
在独立进程内运行 TestExecutor（Playwright），按 long_task JSONL 协议回传事件。
父进程（Celery longrun worker）用 LongRunningTaskRunner tail 本进程输出，
不阻塞任何视图线程——这是 v3 P1-8 的落点。

进程内自检 CANCEL 哨兵（执行间隙检查）。
"""
import argparse
import os
import sys


def main():
    parser = argparse.ArgumentParser(description='自动化编排 UI 套件执行子进程')
    parser.add_argument('--flow-id', required=True)
    parser.add_argument('--suite-id', required=True, type=int)
    parser.add_argument('--engine', default='playwright')
    parser.add_argument('--headless', default='true')
    args = parser.parse_args()

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
    os.environ['DJANGO_ALLOW_ASYNC_UNSAFE'] = 'true'
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

    import django
    django.setup()

    from apps.core.long_task import ensure_run_dir, cancel_requested, JsonlWriter, process_alive
    from apps.automation_flow.models import AutomationFlowRun

    run_dir = ensure_run_dir('automation_flow_flow', str(args.flow_id))
    writer = JsonlWriter(run_dir / 'output.jsonl')

    writer.log(f'UI 执行子进程启动：flow={args.flow_id} suite={args.suite_id}')

    flow = AutomationFlowRun.objects.filter(id=args.flow_id).first()
    if not flow:
        writer.log('flow 不存在', level='error')
        writer.done({'ok': False, 'error': 'flow not found'})
        sys.exit(1)

    from apps.ui_automation.models import TestSuite
    suite = TestSuite.objects.filter(id=args.suite_id).first()
    if not suite:
        writer.log('套件不存在', level='error')
        writer.done({'ok': False, 'error': 'suite not found'})
        sys.exit(1)

    # 心跳后台线程：执行期间持续刷新（防 zombie 判死）
    import threading
    import time
    import django.db

    hb_stop = threading.Event()

    def _heartbeat():
        while not hb_stop.is_set():
            try:
                flow.last_heartbeat = django.utils.timezone.now()
                flow.save(update_fields=['last_heartbeat'])
                django.db.connections.close_all()
            except Exception:
                pass
            hb_stop.wait(15.0)

    hb = threading.Thread(target=_heartbeat, daemon=True)
    hb.start()

    exit_ok = True
    error_msg = ''
    try:
        if cancel_requested(run_dir):
            writer.log('启动前检测到取消哨兵，退出', level='warning')
            writer.done({'ok': False, 'cancelled': True})
            sys.exit(0)

        from apps.ui_automation.test_executor import TestExecutor

        # 每条用例完成 → 写 progress+log（父进程 on_event 推 WS，前端实时可见）
        def _on_case_progress(done, total, case_name, status):
            pct = 10 + int(85 * done / max(total, 1))
            writer.progress(pct, stage='ui-executing', detail=f'{done}/{total} {status} {case_name}')
            writer.log(f'[{done}/{total}] {status}: {case_name}',
                       level=('info' if status == 'passed' else 'warning'))

        executor = TestExecutor(
            test_suite=suite,
            engine=args.engine,
            headless=(args.headless.lower() == 'true'),
            executed_by=flow.creator,
            progress_callback=_on_case_progress,
        )
        # 执行中周期性检查取消（执行器无原生取消，取执行间隙）
        def _watch_cancel():
            import time as _t
            while not hb_stop.is_set():
                if cancel_requested(run_dir):
                    writer.log('检测到取消哨兵，请求终止', level='warning')
                    # kill 自身进程树（Windows Job Object 由父进程负责，此处兜底）
                    try:
                        kill_process_tree(os.getpid())
                    except Exception:
                        os._exit(130)
                _t.sleep(2.0)

        watcher = threading.Thread(target=_watch_cancel, daemon=True)
        watcher.start()

        writer.progress(10, stage='ui-executing')
        executor.run()
        execution = executor.execution
        if execution:
            writer.done({
                'ok': True,
                'execution_id': execution.id,
                'status': execution.status,
                'passed': execution.passed_cases,
                'failed': execution.failed_cases,
                'total': execution.total_cases,
            })
            writer.log(f'UI 执行结束：{execution.status}，通过 {execution.passed_cases} / 失败 {execution.failed_cases}')
        else:
            exit_ok = False
            error_msg = '执行器未产出执行记录'
            writer.done({'ok': False, 'error': error_msg})
    except Exception as exc:
        exit_ok = False
        error_msg = str(exc)[:1500]
        writer.log(f'UI 执行子进程异常: {exc}', level='error')
        writer.done({'ok': False, 'error': error_msg})
    finally:
        hb_stop.set()

    sys.exit(0 if exit_ok else 1)


if __name__ == '__main__':
    main()
