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


def _preflight_env(base_url, login_credentials, headless):
    """环境健康预检：验证被测系统可登录且页面正常渲染（菜单非空）。

    背景（第 17 轮教训）：被测系统维护/重启期间菜单不渲染，32 条用例
    连环失败白跑约 20 分钟。预检失败时直接中止编排并标 failed，
    用户可「重跑」。

    返回 (ok: bool, detail: str)。
    """
    if not base_url:
        return True, '未配置 UI 基础 URL，跳过环境预检'
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return True, f'环境预检跳过（无 playwright）: {exc}'
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=headless,
                args=['--disable-blink-features=AutomationControlled'],
            )
            ctx = browser.new_context(
                viewport={'width': 1920, 'height': 1080},
                ignore_https_errors=True,
            )
            page = ctx.new_page()
            page.goto(base_url, wait_until='networkidle', timeout=30000)
            page.wait_for_timeout(2000)

            if '/login' in (page.url or ''):
                if not login_credentials:
                    browser.close()
                    return False, '环境预检失败：被测系统要求登录，但编排未配置登录凭据'
                account = (login_credentials.get('account')
                           or login_credentials.get('username') or '')
                password = login_credentials.get('password') or ''
                user_sel = ('input[placeholder*="用户名"], input[placeholder*="账号"], '
                            'input[name="username"], input[placeholder*="邮箱"], '
                            'input[placeholder*="手机"]')
                page.locator(user_sel).first.fill(account, timeout=10000)
                page.locator('input[type="password"]').first.fill(password, timeout=10000)
                import re as _re
                btn = page.locator('button').filter(
                    has_text=_re.compile(r'登\s*录|log\s*in', _re.IGNORECASE))
                if btn.count():
                    btn.first.click(timeout=10000)
                else:
                    page.locator('button[type="submit"]').first.click(timeout=10000)
                try:
                    page.wait_for_url(
                        lambda u: '/login' not in (u or ''), timeout=15000)
                except Exception:
                    pass
                page.wait_for_timeout(2000)
                if '/login' in (page.url or ''):
                    browser.close()
                    return False, ('环境预检失败：登录被测系统失败'
                                   '（凭据无效或系统异常），仍停留在登录页')
                page.goto(base_url, wait_until='networkidle', timeout=30000)
                page.wait_for_timeout(2000)

            menu_count = page.evaluate(
                "() => document.querySelectorAll('.el-menu-item, "
                ".el-sub-menu__title').length")
            body_len = page.evaluate(
                "() => (document.body.innerText || '').length")
            current_url = (page.url or '')[:120]
            browser.close()

        if menu_count == 0:
            return False, (f'环境预检失败：被测系统页面未渲染菜单（0 项，URL={current_url}），'
                           '系统可能维护/重启/发布中，已中止本次执行（可稍后重跑）')
        if body_len < 100:
            return False, (f'环境预检失败：被测系统页面近乎空白（正文 {body_len} 字符），'
                           '已中止本次执行（可稍后重跑）')
        return True, f'环境预检通过：登录正常，菜单 {menu_count} 项'
    except Exception as exc:
        return False, f'环境预检失败：无法访问被测系统（{str(exc)[:120]}），已中止本次执行'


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

        # 登录凭据同步：优先编排自身 input_config（创建时填写的登录凭据），
        # 回退编排来源运行（S2 接口扫描）的加密凭据。解密后仅在子进程内存使用，不写日志明文。
        login_credentials = {}
        try:
            enc = None
            own = (getattr(flow, 'input_config', None) or {}).get('credentials_enc')
            if own:
                enc = own
            else:
                src = flow.source_run
                enc = ((src.input_config or {}).get('api_scan') or {}).get('credentials_enc') if src else None
            if enc:
                import json as _json
                from apps.api_testing.crypto import VariableCrypto
                login_credentials = _json.loads(VariableCrypto().decrypt(enc))
                writer.log('已同步登录凭据（加密存储，仅在内存解密使用）')
            else:
                writer.log('未配置登录凭据（创建编排时可在对话框填写），共享登录态将不可用')
        except Exception as exc:
            writer.log(f'登录凭据同步失败（不阻断，继续执行）: {exc}', level='warning')
            login_credentials = {}

        # 环境健康预检：被测系统异常（维护/重启/发布中）时提前中止，
        # 避免整批用例连环失败白跑（第 17 轮教训）。失败标记 flow failed，可重跑。
        try:
            pre_ok, pre_detail = _preflight_env(
                base_url=(flow.ui_base_url or '').rstrip('/'),
                login_credentials=login_credentials,
                headless=(args.headless.lower() == 'true'),
            )
            writer.log(pre_detail, level=('info' if pre_ok else 'error'))
            if not pre_ok:
                flow.status = AutomationFlowRun.STATUS_FAILED
                flow.error_message = pre_detail[:500]
                flow.save(update_fields=['status', 'error_message', 'updated_at'])
                writer.progress(100, stage='ui-executing', detail='环境预检失败')
                writer.done({'ok': False, 'preflight_failed': True,
                             'error': pre_detail[:200]})
                sys.exit(1)
        except Exception as exc:
            writer.log(f'环境预检异常（不阻断，继续执行）: {exc}', level='warning')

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
            login_credentials=login_credentials,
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
