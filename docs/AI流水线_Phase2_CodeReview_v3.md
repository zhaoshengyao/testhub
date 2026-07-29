# Phase 2 接口自动化 · 三次代码复审（v3 · 含 Phase 3 Allure 闭环）

> 复审对象：
> 1. 首两轮已修复项（hybrid 域名过滤 / post_data 属性 / 进度单调）回归核验
> 2. 新增 Phase 3 闭环：`execute_and_report` action + `allure_builder.py`
> 复审时间：2026-07-24
> 前置：`AI流水线_Phase2_CodeReview.md`、`AI流水线_Phase2_CodeReview_v2.md` 承重项均已闭环

## 结论：**PASS（可上线 MVP）**

新增的 Phase 3 Allure 闭环逻辑正确（4 测试覆盖执行→Allure→权限→幂等），无阻断性 bug。
本轮记录 **1 个 P2（健壮性，非阻塞）+ 3 个 P3（非阻塞）**，并当场修复 P3-1（硬编码 `/media/` 前缀）。

---

## 一、Phase 3（Allure 闭环）审查

### 已验证正确的关键点（PASS）

| 项 | 验证方式 | 结论 |
|----|---------|------|
| `execute_and_report` 仅取 HTTP 接口 | 读 `views.py:298` `request_type='HTTP'` | ✅ WebSocket 被正确过滤（测试 `test_execute_and_report_no_http` / WS 排除） |
| 复用同名 TestSuite（幂等） | `get_or_create(name=f"采集集合-{cid}")` + 先删后建 `testsuiterequest_set` | ✅ 重复执行不累积（测试 `test_execute_and_report_idempotent`） |
| 执行引擎签名匹配 | `execution_engine.py:197` `execute_test_suite(self, test_suite, executed_by, execution=None, environment=None)`；视图 `execute_test_suite(suite, executed_by=..., environment=None)` | ✅ 一致，返回 `{'execution': ...}` |
| 权限隔离 | `self.get_object()` 基于 `get_queryset`（owner\|members 过滤） | ✅ 其他用户 404（测试 `test_permission_denied_for_other_user`） |
| Allure 降级 | 测试环境无 Allure/Java → 自动降级简单 HTML + summary 模板 | ✅ 不阻断（日志 `Allure (MISSING)…使用简单报告`） |
| `allure_builder` 与旧 `generate_allure_report` 行为一致 | 旧逻辑整体平移为模块级函数 | ✅ `generate_allure_report` action 改为调用 `build_allure_report` |

### P2（建议，非阻塞）：`execute_and_report` 同步阻塞执行

- **位置**：`apps/api_testing/views.py:285` `execute_and_report`
- **现象**：在 HTTP 请求处理内**同步**跑真实 HTTP 执行（遍历集合全部接口逐个发请求）。集合接口多 / 目标站点慢 / 目标为内网地址时，整个 API 调用会挂起直至 Web 服务器或 DRF 超时，用户侧可能收到 500，而执行可能已部分落地。
- **影响**：大集合不可用、前端进度不可见、易触发网关超时。
- **建议**：将执行+报告生成搬入 Celery 任务，该 action 仅创建执行任务并返回 `execution_id`，前端轮询状态。与「流水线 Phase 1 已用 Celery」风格一致。
- **状态**：⚠️ 非阻塞，列入后续；本轮回退实现保持同步以匹配现有 MVP。

### P3（非阻塞）

- **P3-1（已修复）`build_allure_report` 硬编码 `/media/` 前缀**：
  - 原 `return f'/media/api-testing/allure-reports/execution_{id}/summary.html'`，若 `settings.MEDIA_URL` 不是 `/media/` 则链接失效。
  - 修复：改为 `f"{settings.MEDIA_URL.rstrip('/')}/api-testing/allure-reports/execution_{id}/summary.html"`，与 `MEDIA_ROOT` 实际落盘路径对应。
- **P3-2** `testsuiterequest_set.all().delete()` 后重建存在并发竞态（同一集合并发触发两次时短暂不一致）。低概率，MVP 可接受。
- **P3-3** Allure 结果 JSON 时间戳固定 `start = now-1000ms`（1s 时长写死），Allure 趋势图时长不准（仅展示影响，不影响判定）。

---

## 二、Phase 2 回归核验（首两轮承重项）

| 承重项 | 状态 | 核验 |
|--------|------|------|
| P1 `req.post_data` 当 property 读 | ✅ 保持 | `traffic_capture.py:378` `_safe_post_data` 读属性 |
| P2 进度单调递增 92→95→98→100 | ✅ 保持 | `services.py` Stage4-6 进度值 |
| P2-2 hybrid 域名过滤 | ✅ 保持 | `traffic_capture.py:93` `_build_allow_domains` + `_host_allowed` |
| `_build_allow_domains` 字符串容错 | ✅ 保持 | 字符串按逗号/空格拆分 |

---

## 三、安全（按既定口径不阻塞，仅记录）

- `execute_and_report` 执行采集到的真实请求（可能指向内网/元数据地址）→ **SSRF**，与 Phase 2 采集同源风险一致，记录不阻塞。
- 凭据经 Celery broker 明文（Phase 2 已记录）。
- Allure 报告落 `MEDIA_ROOT` 且以 `/media/` 暴露，**可能含接口路径/响应片段**，需配合鉴权/MEDIAMiddleware 限制访问。建议报告 URL 加一次性 token 或限定内网访问。

---

## 四、测试

- Phase 3：`apps/api_testing/tests_phase3.py` 4 测试全绿。
- 受影响 3 app 共 **165 测试 OK（无回归）**。

## 五、下一步

- 实现「browser-use AI 智能探索」采集模式（见 `AI流水线_Phase3_browser_use设计.md`）：
  在 `api_scan` 配置新增 `explore_mode`（`manual` / `ai_explore`）与 `goal`，
  `ai_explore` 模式由 browser-use Agent 自主导航目标站点并借助 `BrowserProfile.record_har_path`
  原生录制流量，再经 hybrid 域名过滤后落入同一 HAR→入库链路。
