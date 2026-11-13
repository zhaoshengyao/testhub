# -*- coding: utf-8 -*-
"""
Self-Heal 自愈定位冒烟测试（无需浏览器）
======================================

直接走真实的「自愈定位」LLM 调用链路，验证对"只有文本的元素"也能从 LLM 返回
的有效编号 round-trip 成合法定位器（xpath）。不依赖 Playwright/Selenium，用一份
"人工构造的页面快照"代替浏览器快照，因此可在没有浏览器、没有 Django 测试库的
任意环境跑。

链路：
    _build_messages  ->  _call_llm_sync  ->  _extract_json_obj  ->  _element_to_locator

LLM 来源优先级（谁提供 base_url/api_key/model 都行，只要是 OpenAI 兼容端点）：
    1. CLI 参数 --base-url/--api-key/--model（最高优先，用于临时覆盖）
    2. DB 中 AIModelConfig 配置（默认走与自愈引擎一致的回退链）：
         ui_self_heal（可选专用自愈模型）→ browser_use_text（自动跟随你已有的
         浏览器模型配置，指向内网网关即可）。两者皆无才往下走。
    3. 兜底：本机 Ollama（http://localhost:11434/v1，仅当 DB 里没有任何自愈/
        浏览器模型配置时，用于纯本地联调）

也就是说：你有内网 LLM 且「AI 模型配置」里 browser_use_text 指向它（默认就是这样），
本脚本会自动跟随它，根本不需要 Ollama。Ollama 只是"没配 DB 时的本地兜底"。
（自愈引擎的 _resolve_heal_config 使用同一回退链，故脚本真实反映生产行为。）

前置（用内网 LLM 时）：
    1. 「AI 模型配置」里 browser_use_text（或 ui_self_heal）指向你内网 OpenAI
       兼容网关、且填好 model/api_key。换 LLM 只改这一处，自愈自动跟随。
用 Ollama 兜底时：
    1. 本机已 ollama serve
    2. 已 pull 小模型，如 ollama pull qwen2.5:0.5b

运行（项目 venv）：
    venv/Scripts/python.exe scripts/smoke_test_self_heal.py
    venv/Scripts/python.exe scripts/smoke_test_self_heal.py --base-url https://llm.internal/v1 --model gpt-4o
"""

import argparse
import os
import re
import sys
import time

# ---- 让脚本能 import 项目模块（不强制依赖 Django 测试库）----------------
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')

import django

try:
    django.setup()
    DJANGO_OK = True
except Exception as e:  # noqa: BLE001
    DJANGO_OK = False
    sys.stderr.write(f"[warn] Django 初始化失败，将跳过 DB 配置读取: {e}\n")

from apps.ui_automation import self_heal  # noqa: E402


def _make_cfg(base_url, api_key, model_name):
    """构造一个 duck-typed 配置对象（_call_llm_sync 只读取三个属性）。"""
    class _Cfg:
        def __init__(self, b, k, m):
            self.base_url = b
            self.api_key = k
            self.model_name = m
    return _Cfg(base_url, api_key, model_name)


def _ollama_models(base_url, timeout=5.0):
    """通过 Ollama 原生 /api/tags 列出已安装模型（仅用于 Ollama 兜底时的探活）。"""
    root = re.sub(r'/v\d+/?$', '', base_url.rstrip('/'))
    try:
        import httpx
        for path in ('/api/tags', '/v1/models'):
            try:
                r = httpx.get(root + path, timeout=timeout)
            except Exception:  # noqa: BLE001
                continue
            if r.status_code == 200:
                data = r.json()
                if 'models' in data:
                    return [m['name'] for m in data.get('models', [])]
                if 'data' in data:
                    return [m['id'] for m in data.get('data', [])]
    except Exception:  # noqa: BLE001
        pass
    return []


def _run_case(cfg, elements, element_desc, action_type):
    """跑一个自愈用例，返回 (ok, index, locator, raw)。"""
    messages = self_heal._build_messages(elements, element_desc, action_type, None)
    content = self_heal._call_llm_sync(cfg, messages)
    if not content:
        return False, None, None, None
    parsed = self_heal._extract_json_obj(content)
    if not parsed:
        return False, None, None, content
    idx = parsed.get('index')
    if idx is None:
        return True, None, None, content  # LLM 诚实返回无匹配
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        return False, idx, None, content
    target = next((e for e in elements if e['num'] == idx), None)
    if not target:
        return False, idx, None, content
    locator = self_heal._element_to_locator(target)
    return True, idx, locator, content


def main():
    parser = argparse.ArgumentParser(description='Self-Heal locator smoke test')
    parser.add_argument('--base-url', default=None,
                        help='覆盖 LLM base_url（OpenAI 兼容）。默认按回退链读 DB 配置，再回退 Ollama')
    parser.add_argument('--api-key', default=None, help='覆盖 api_key')
    parser.add_argument('--model', default=None, help='指定模型名')
    parser.add_argument('--role', default=None,
                        help='指定单一 DB 角色覆盖默认回退链（默认: ui_self_heal→browser_use_text）')
    parser.add_argument('--no-db', action='store_true', help='跳过 Django AIModelConfig 读取')
    args = parser.parse_args()

    # DB 角色回退链（与自愈引擎 _resolve_heal_config 保持一致）
    role_chain = [r.strip() for r in args.role.split(',')] if args.role else ['ui_self_heal', 'browser_use_text']

    print('=' * 64)
    print(' Self-Heal 自愈定位冒烟测试')
    print('=' * 64)

    base_url = None
    model_name = args.model
    api_key = None

    # 1) DB 配置（默认回退链：ui_self_heal → browser_use_text，内网 LLM 走这条）
    if DJANGO_OK and not args.no_db:
        try:
            from apps.requirement_analysis.models import AIModelConfig
            db_cfg = None
            for role in role_chain:
                db_cfg = AIModelConfig.objects.filter(role=role, is_active=True).first()
                if db_cfg:
                    print(f'[DB] 命中角色={role}: base={db_cfg.base_url} model={db_cfg.model_name}')
                    break
            if db_cfg:
                base_url = db_cfg.base_url
                if not model_name:
                    model_name = db_cfg.model_name
                api_key = db_cfg.api_key
        except Exception as e:  # noqa: BLE001
            print(f'[DB] 读取失败（忽略）: {e}')

    # 2) CLI 覆盖（最高优先）
    if args.base_url:
        base_url = args.base_url
    if args.api_key:
        api_key = args.api_key

    # 3) 兜底 Ollama
    using_ollama = False
    if not base_url:
        base_url = 'http://localhost:11434/v1'
        using_ollama = True

    # 4) 仅 Ollama 兜底时探活 + 自动选模型
    if using_ollama:
        installed = _ollama_models(base_url)
        if installed:
            print(f'[probe] Ollama 可达，已安装模型: {installed}')
            if not model_name:
                model_name = installed[0]
                print(f'[probe] 自动选择模型: {model_name}')
        else:
            print('[probe] 未能从 /api/tags 获取模型列表（Ollama 未启动？用 --model 指定后继续）')
            if not model_name:
                model_name = 'qwen2.5:0.5b'
    elif not model_name:
        print('[info] 使用 DB 内网 LLM；未指定 --model，由服务端决定模型')

    if api_key is None:
        api_key = 'ollama'  # _call_llm_sync 对空 key 传占位；内网若有 key 应已在 DB 中

    print(f'[config] source={"Ollama兜底" if using_ollama else ("CLI" if args.base_url else "DB")} '
          f'base_url={base_url}  model={model_name}  api_key={"<set>" if api_key else "<empty>"}')
    cfg = _make_cfg(base_url, api_key, model_name)

    # 5) 构造一份"登录页"可见可交互元素快照（替代真实浏览器快照）
    elements = [
        {'num': 1, 'tag': 'input', 'text': '', 'id': 'username', 'name': 'username',
         'placeholder': '用户名', 'aria_label': '', 'role': ''},
        {'num': 2, 'tag': 'input', 'text': '', 'id': 'password', 'name': 'password',
         'placeholder': '密码', 'aria_label': '', 'role': ''},
        {'num': 3, 'tag': 'button', 'text': '登录', 'id': '', 'name': '',
         'placeholder': '', 'aria_label': '', 'role': 'button'},
        {'num': 4, 'tag': 'a', 'text': '忘记密码', 'id': '', 'name': '',
         'placeholder': '', 'aria_label': '', 'role': ''},
        {'num': 5, 'tag': 'button', 'text': '注册', 'id': 'reg', 'name': '',
         'placeholder': '', 'aria_label': '', 'role': 'button'},
    ]

    cases = [
        # (描述, 动作, 期望编号, 期望定位器前缀)
        ('登录按钮', 'click', 3, 'xpath'),          # P0 修复点：纯文本 -> xpath
        ('用户名输入框', 'input', 1, 'id'),          # 稳定属性优先
        ('注册按钮', 'click', 5, 'id'),             # id=reg 优先于文本
    ]

    print('-' * 64)
    print(' 用例执行')
    print('-' * 64)
    all_ok = True
    for i, (desc, action, expect_idx, expect_strategy) in enumerate(cases):
        if i > 0:
            time.sleep(1.5)  # 网关常有限流，用例间留间隔避免自触发 429
        ok, idx, locator, raw = _run_case(cfg, elements, desc, action)
        status = 'PASS' if (ok and idx == expect_idx and locator and locator[0] == expect_strategy) else 'FAIL'
        if status == 'FAIL':
            all_ok = False
        print(f' [{status}] {desc}/{action}: LLM返回index={idx} -> locator={locator}')
        if raw and (idx != expect_idx):
            print(f'         raw: {raw[:120]}')

    # 6) 负向用例：描述一个不存在的元素，期望 LLM 返回 null（诚实拒绝）
    print('-' * 64)
    print(' 负向用例（元素不存在，期望 index=null）')
    print('-' * 64)
    ok, idx, locator, raw = _run_case(cfg, elements, '退出登录链接', 'click')
    if ok and idx is None:
        print(' [PASS] LLM 诚实返回无匹配 (index=null)')
    else:
        # 不一定失败：小模型可能硬选一个。仅提示，不判 FAIL。
        print(f' [INFO] LLM 返回 index={idx} locator={locator}（模型未必会诚实返回null，属正常）')

    print('=' * 64)
    if all_ok:
        print(' 结论: PASS —— 自愈定位链路经真实 LLM 调用验证通过')
    else:
        print(' 结论: FAIL —— 至少一个用例未达预期，请检查 LLM 配置/网络')
    print('=' * 64)
    sys.exit(0 if all_ok else 1)


if __name__ == '__main__':
    main()
