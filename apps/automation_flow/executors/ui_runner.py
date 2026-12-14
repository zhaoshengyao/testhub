# -*- coding: utf-8 -*-
"""UI 套件执行子进程入口（方案 v3 Stage D）。

以 `python -m apps.automation_flow.executors.ui_runner --flow-id X --suite-id N` 启动；
在独立进程内运行 TestExecutor（Playwright），按 long_task JSONL 协议回传事件。
父进程（Celery longrun worker）用 LongRunningTaskRunner tail 本进程输出，
不阻塞任何视图线程——这是 v3 P1-8 的落点。

进程内自检 CANCEL 哨兵（执行间隙检查）。
"""
import argparse
import json
import os
import re
import sys
from datetime import timedelta


def _refresh_binding_counts(flow):
    """剥完 [需人工绑定] 前缀后重算 artifacts 待绑定计数（与 services.bind_steps 同口径）。"""
    from apps.ui_automation.models import TestCaseStep
    arts = flow.artifacts or {}
    arts['needs_manual_binding'] = TestCaseStep.objects.filter(
        test_case_id__in=arts.get('ui_case_ids') or [],
        description__startswith='[需人工绑定] ').count()
    cm = arts.get('case_map') or {}
    for case_id, info in cm.items():
        if isinstance(info, dict) and info.get('ui_case_id'):
            info['needs_binding'] = TestCaseStep.objects.filter(
                test_case_id=info['ui_case_id'],
                description__startswith='[需人工绑定] ').count()
    flow.artifacts = arts
    flow.save(update_fields=['artifacts', 'updated_at'])


def _backfill_healed_steps(suite, flow, writer):
    """自愈回填闭环：扫本轮 suite 的用例执行日志，healed 步骤登记元素并绑定。

    executor 对 [需人工绑定] 步骤做 LLM 兜底定位成功后，step_result 携带
    healed/step_id/healed_locator/page_url 并随 execution_logs 落库；
    此处把定位结果沉淀为 Element（自愈自注册）、绑回步骤、剥标记、刷新计数。
    """
    from django.utils import timezone as _tz
    from apps.ui_automation.models import (
        Element, LocatorStrategy, TestCaseExecution, TestCaseStep)

    if suite is None:
        return 0
    since = _tz.now() - timedelta(hours=2)
    healed_steps = {}  # step_id -> {'strategy', 'value', 'page_url'}
    for ce in TestCaseExecution.objects.filter(
            test_suite=suite, execution_source='suite', created_at__gte=since):
        logs = ce.execution_logs
        if not logs:
            continue
        try:
            steps = json.loads(logs) if isinstance(logs, str) else (logs or [])
        except Exception:
            continue
        if not isinstance(steps, list):
            continue
        for st in steps:
            if (isinstance(st, dict) and st.get('healed')
                    and st.get('step_id') and st.get('healed_locator')):
                healed_steps[int(st['step_id'])] = {
                    'strategy': st['healed_locator'].get('strategy') or 'css',
                    'value': st['healed_locator'].get('value') or '',
                    'page_url': st.get('page_url') or '',
                }
    if not healed_steps:
        return 0

    bound = 0
    for step_id, info in healed_steps.items():
        try:
            step = TestCaseStep.objects.select_related('test_case').get(id=step_id)
        except (TestCaseStep.DoesNotExist, ValueError):
            continue
        if not (step.description or '').startswith('[需人工绑定] '):
            continue  # 已绑定过（重跑幂等）
        desc = step.description.replace('[需人工绑定] ', '', 1).strip()
        page_path = ''
        if info['page_url']:
            m = re.match(r'https?://[^/]+(/[^?#]*)?', info['page_url'])
            page_path = (m.group(1) if m else info['page_url']) or ''
        strategy_obj, _ = LocatorStrategy.objects.get_or_create(name=info['strategy'])
        element, created = Element.objects.get_or_create(
            project=flow.project,
            locator_strategy=strategy_obj,
            locator_value=info['value'][:500],
            defaults={
                'name': f'{desc[:60]}@{page_path}'[:200],
                'description': f'自动化编排自愈登记（源步骤 #{step_id}）：{desc}'[:500],
                'element_type': 'INPUT' if ('输入' in desc or '填写' in desc) else 'BUTTON',
                'page': page_path[:200],
                'validation_status': 'VALID',
                'validation_message': '自动化执行自愈定位成功自动登记',
            })
        step.element = element
        step.description = desc
        step.save(update_fields=['element', 'description'])
        bound += 1
        # 自愈审计（WP4）：AI 改动测试资产必须可查可回滚
        try:
            from apps.automation_flow.models import SelfHealAudit
            SelfHealAudit.objects.create(
                flow=flow, element=element, step=step,
                action='create' if created else 'reuse',
                strategy=info['strategy'][:50],
                locator_value=info['value'][:500],
                page_path=page_path[:200],
                step_desc=desc[:500],
            )
        except Exception as audit_exc:
            writer.log(f'自愈审计写入失败（不影响回填）: {audit_exc}', level='warning')
        writer.log(f"自愈登记元素{'（新建）' if created else '（复用）'}: {desc} → "
                   f"{info['strategy']}={info['value']} @ {page_path or '?'}")
    if bound:
        _refresh_binding_counts(flow)
        writer.log(f'自愈回填完成：{bound} 个未绑定步骤已自动登记元素并绑定，'
                   f'剩余待绑定 {flow.artifacts.get("needs_manual_binding", "?")}')
    return bound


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

        # 执行配置（编排级 execution_config）：用例间隔 / 失败自动重试
        exec_cfg = flow.execution_config or {}
        try:
            case_interval_ms = int(exec_cfg.get('case_interval_ms', 0))
        except (TypeError, ValueError):
            case_interval_ms = 0
        case_interval_ms = max(0, min(case_interval_ms, 60000))
        retry_failed_once = bool(exec_cfg.get('retry_failed_once', True))
        if exec_cfg:
            writer.log(f"执行配置: 用例间隔 {case_interval_ms}ms · 失败自动重试 {'开' if retry_failed_once else '关'}")

        executor = TestExecutor(
            test_suite=suite,
            engine=args.engine,
            headless=(args.headless.lower() == 'true'),
            executed_by=flow.creator,
            progress_callback=_on_case_progress,
            login_credentials=login_credentials,
            case_interval_ms=case_interval_ms,
            retry_failed_once=retry_failed_once,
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
            # 自愈回填闭环：未绑定步骤被 LLM 兜底定位并执行成功后，
            # 登记 Element + 绑回步骤 + 刷新 artifacts 待绑定计数
            try:
                backfilled = _backfill_healed_steps(executor.test_suite, flow, writer)
            except Exception as exc:
                writer.log(f'自愈回填异常（不影响执行结果）: {exc}', level='warning')
                backfilled = 0
            writer.done({
                'ok': True,
                'execution_id': execution.id,
                'status': execution.status,
                'passed': execution.passed_cases,
                'failed': execution.failed_cases,
                'total': execution.total_cases,
                'backfilled_bindings': backfilled,
            })
            writer.log(f'UI 执行结束：{execution.status}，通过 {execution.passed_cases} / 失败 {execution.failed_cases}'
                       + (f'，自愈回填绑定 {backfilled} 个步骤' if backfilled else ''))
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
