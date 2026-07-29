# AI 测试流水线 Phase 2 接口自动化 —— 代码实现审查

**审查对象**：`docs/AI流水线_Phase2详细设计.md` v2.3 的落地实现
**审查时间**：2026-07-24
**审查方式**：逐文件读取实际代码，对照 v2.3 设计与 v2.3 复审报告，交叉核验契约与测试覆盖

## 一、结论

**总体：PASS（可上线 MVP）**。实现与 v2.3 设计高度一致，状态机/落库契约/前端深链均正确。
审查中发现 **1 个 P1（已当场修复）+ 1 个 P2（已修复）+ 1 个 P2（建议修，含设计权衡）+ 5 个 P3（非阻塞）**。

> 安全类（明文凭据、SSRF、回放污染、反爬）按用户既定要求不阻塞，仅记录。

## 二、P1 —— 已修复

### P1-1 `req.post_data()` 把 property 当 method 调用，真实浏览器下所有请求体静默丢失
- **位置**：`apps/ui_automation/traffic_capture.py:295` `_safe_post_data`
- **根因**：Playwright `Request.post_data` 是 **property**（`def post_data(self) -> Optional[str]`，见 `playwright/async_api/_generated.py:147`），不是 method。`req.post_data()` 触发 `TypeError: 'str' object is not callable`，被函数内 `try/except` 吞掉返回 `""`。
- **影响**：所有 POST/PUT 请求体在真实浏览器采集时**全部丢失**，落库的 `ApiRequest.body` 恒为空 → 接口自动化无法发送正确请求体。单测未捕获（pipeline 测试 mock 了 `capture_traffic`，traffic_capture 测试用纯快照字典、未触及 `req.post_data` 真实属性）。
- **修复**：改为 `data = req.post_data`（读 property）。已加回归测试 `test_safe_post_data_reads_property`（用 FakeReq property 对象验证）。
- **状态**：✅ 已修，15 个 Phase 2 测试全绿。

## 三、P2 —— 进度抖动已修；域名过滤建议修

### P2-1（已修）进度回退抖动
- **位置**：`apps/pipeline/services.py` Stage 4-6
- **现象**：`reviewing=90` → `api_scanning=80` → `api_importing=90` → `api_analyzing=95`，进度先跌后涨，前端进度条倒退。v2.3 复审 P1-imp 已预警"状态抖动"。
- **修复**：调整为 `api_scanning=92 / api_importing=95 / api_analyzing=98`，相对 reviewing(90) 单调递增。旧 `completed` 块已删除、统一收尾在 api 阶段后（无死代码），P1-2 复审项落实正确。
- **状态**：✅ 已修。

### P2-2（建议修）`domains` 配置未强制过滤，导入集合含跨域噪声
- **位置**：`capture_traffic`（采集器）+ `HarImporter`（filter_domain 空）
- **现象**：
  - 前端 `PipelineList.vue` 已采集 `api_domains` 并下发到 `api_scan.domains`；
  - 但 `run_phase1` 把 `api_scan_cfg` 整体作 `options={}` 传给 `capture_traffic_sync`，采集器内部**未读 `domains` 过滤**；
  - `HarImporter.__init__` 的 `filter_domain = options.get("filter_domain", "")` 因 options 空而恒为空，不触发 `_domain_match` 过滤。
  - 结果：采集器拦截**所有** xhr/fetch（含跨域 CDN/analytics/OAuth 第三方端点），导入集合混入噪声端点。
- **设计权衡**：硬过滤可能误伤"页面在 www、API 在 api 同组织跨域"的真实接口。两种合理选择：
  1. `domains` 非空时按 hostname 精确/后缀匹配过滤（采集器或 HarImporter 二选一设 `filter_domain`）；
  2. 保留"捕获同页触发全部请求"语义，但在文档/UI 明确告知 MVP 不过滤，由用户事后在接口自动化页清理。
- **建议**：默认采用方案 1（有 domains 时过滤，无 domains 时不过滤），实现约 5 行。
- **状态**：⚠️ 未改（需用户决策过滤策略），不影响主链路正确性。

## 四、P3 —— 非阻塞

- **P3-1** `storage_state`：`capture_traffic` 返回登录态但未在 `run_phase1` 消费（v2.3 复审已标注）。可后续用于免登录复跑；MVP 不影响。
- **P3-2** 凭据明文经 Celery broker：凭据经 `run_pipeline_phase1.delay(id, api_credentials=...)` 透传，明文落在 Redis 任务消息体。内部环境可接受，与"不落库"一致；属明文传输，非阻塞。
- **P3-3** 失败后重跑丢凭据：凭据未持久化，任何重跑（手动重试/失败重触发）均无凭据 → 无法重新登录。属"不落明文"权衡，可接受；如需重跑支持需 UI 重新提交。
- **P3-4** 重跑不重分析：`result.items` 仅含成功创建的 ApiRequest（skip 的不在）；幂等重跑（skip_existing 全跳过）时 `api_ids=[]` → `analyze_api_requests([])` 直接返回，不重试分析。若首跑 analyze 失败，重跑不会补分析。建议记录 analyze 失败标记以便手动触发。
- **P3-5** `AIServiceConfig.role='description'` 无激活配置时 analyze 静默跳过（符合设计）；写回 `assertions` 字段已确认 `ApiRequest.assertions` 为 JSONField，OK。

## 五、已验证正确的关键点（PASS）

| 项 | 验证方式 | 结论 |
|----|---------|------|
| 状态机统一收尾 | 读 `services.py` Stage 4-6 + 末尾 completed | ✅ 旧块已删，completed 在 api 阶段后 |
| HAR 结构兼容性 | pipeline 集成测试**未 mock HarImporter**，真实 `import_data(har)` 跑通 | ✅ `postData` 大写、headers/queryString 为 `[{name,value}]`、response.status 全部匹配 |
| `importer.collection` 取真实 id | 读 `base.py`：`_get_or_create_collection` 已 `self.collection = ...` | ✅ P3-3 落实 |
| serializer P2-5 校验 + 凭据剥离 | 读 `serializers.py` validate/create | ✅ 可见性 `Q(owner\|members)`；account/password 不落 input_config |
| 凭据 runtime 透传链路 | 读 `views.py`（save 前从 validated_data 取）/ `tasks.py` / `services.py` | ✅ 一致 |
| 前端提交 payload | 读 `PipelineList.vue:316-339` | ✅ 含 enabled/api_project_id/target_url/mode/domains/account/password |
| 前端深链 | 读 `InterfaceManagement.vue:3031-3061` onMounted | ✅ 读 route.query.projectId/collectionId 自动选 ApiProject+集合 |
| 全量回归 | 受影响 3 app 154 测试 + 既有 test_status_choices 同步 | ✅ 全绿；前端 `npm run build` EXIT 0 |

## 六、测试覆盖评估

- **已覆盖**：run_phase1 编排（抓包 mock / HarImporter 真实 / analyze mock）、幂等（skip_existing 不重复建）、api_project_id 越权校验、凭据不落库、analyze 失败不阻断、LLM 失败标记、`_looks_like_api`/`_to_har_entry` 纯函数。
- **盲区（本次已补）**：`req.post_data` property 用法（真实浏览器属性）—— 原测试全 mock，已加 `test_safe_post_data_reads_property` 回归锁。
- **仍建议补**：traffic_capture 与真实 HarImporter 端到端（需 Playwright 环境，CI 可标 `@skipUnless`）。

## 七、实现前 Checklist 复核（来自 v2.3 复审）

| 复审强制项 | 落实 |
|-----------|------|
| ① 删除 services.py:298-303 旧 completed 块 | ✅ 已删，Stage4-6 非死代码 |
| ② account/password 落库口径矛盾 | ✅ §六 不落明文，凭据 runtime 透传（serializer 剥离 + views 提取 + tasks 传参） |

两项强制项均落实，无口径矛盾。

## 八、建议后续动作（按优先级）

1. **（P2-2）决定域名过滤策略并实现**（5 行级改动）。
2. **（P3-4）analyze 失败标记**：artifacts 记录 `api_analyze_failed`，便于手动重触发。
3. **（P3-1）storage_state 复用**：支持失败后免登录复跑，减少重输凭据。
4. 真浏览器 e2e 测试纳入可选 CI。
