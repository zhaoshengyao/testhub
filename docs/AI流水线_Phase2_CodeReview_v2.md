# Phase 2 接口自动化 · 二次代码复审（v2）

> 复审对象：`apps/ui_automation/traffic_capture.py` 的 hybrid 域名过滤实现（P2-2）+ 整体回归核验
> 复审时间：2026-07-24
> 前置：首轮复审 `AI流水线_Phase2_CodeReview.md` 已修复 P1 `post_data` 属性误用、P2 进度抖动；P2-2 域名过滤已按推荐的 hybrid 策略实现。

## 结论：**PASS（可上线 MVP）**

首轮复审的全部承重项已闭环，本轮新增 1 个 P2 健壮性 bug（hybrid 过滤对 `domains` 类型敏感）**已当场修复并加回归测试**。其余为 P3 非阻塞备注。

---

## 本轮新发现并修复

### 🟠 P2（已修复）：`domains` 字符串误传导致 allowlist 按字符炸裂
- **位置**：`traffic_capture.py::_build_allow_domains`
- **问题**：原实现 `{str(d).strip().lower() for d in domains if d}` 假设 `domains` 是 list。若调用方误传字符串（序列化器未强制 list 类型），集合推导会**逐字符迭代** → allowlist 变成 `{'a','p','i','.',...}`，`_host_allowed` 对真实 host 全不匹配 → **所有请求被静默丢弃**（扫描"看起来成功但 0 接口"）。
- **修复**：`_build_allow_domains` 容错——`domains` 为 `str` 时按逗号/空格拆成列表再处理；并加回归测试 `test_build_allow_domains_string_input_no_char_explosion` 锁定。
- **建议（非阻塞）**：序列化器 `PipelineRunCreateSerializer.validate` 中对 `api_scan.domains` 补一条"若存在则须为 list"的 `ValidationError`，把客户端错误挡在 400 而非静默丢数据。当前防御已覆盖，故未强制。

---

## 首轮修复回归核验（全部 OK）

| 项 | 状态 | 核验方式 |
|----|------|----------|
| P1 `req.post_data` 当 property 读 | ✅ 保持 | `test_safe_post_data_reads_property`（FakeReq property 对象） |
| P2 进度单调递增 92→95→98→100 | ✅ 保持 | `run_phase1` Stage4-6 进度值复核 |
| P2-2 hybrid 域名过滤 | ✅ 实现并验证 | `DomainFilterTests`（5 测试）+ 本轮 string 容错测试 |

## hybrid 过滤行为核验

| 场景 | allow_domains | 结果 |
|------|---------------|------|
| 显式 `domains:["api.shop.com"]` | `{api.shop.com}` | 保留跨子域真实接口；`www.shop.com` 的 fetch 若未列入则丢弃（符合 allowlist 语义） |
| `domains` 为空 + `target_url=https://www.shop.com` | `{shop.com}`（eTLD+1 兜底） | 保留 `api.shop.com`/`www.shop.com`，丢弃 `google-analytics.com`/`cdn.jsdelivr.net` |
| `domains` 误传字符串 | 拆词后正确 | 不再按字符炸裂 |

## 已确认正确的关键点（PASS）

- **采集侧过滤取代 importer 过滤**：`capture_traffic` 自带 `_build_allow_domains`+`_host_allowed`，`HarImporter` 的 `filter_domain` 不再依赖（`options={}` 仍空，但无影响）。
- **链路接通**：`run_phase1` Stage4 `capture_traffic_sync(..., api_scan_cfg.get('domains'))` 透传正确；凭据仍走 `creds`（task 参数），未混入 `api_scan_cfg`（options）。
- **`_crawl` 同域遍历 + 采集器域名过滤不冲突**：遍历只点同 exact-netloc 链接，但 XHR 到 api 子域仍被 `_on_request` 捕获并按 registrable 域放行。
- **HAR 兼容**：集成测试未 mock `HarImporter`，真实 `import_data` 跑通（首轮已验证）。
- **多段 TLD 兜底**：`_MULTI_PART_TLDS` 覆盖 `co.uk`/`com.cn`/`com.tw`/`com.hk` 等，eTLD+1 提取正确；IP 原样返回不误判。

## 非阻塞 P3（记录，不阻塞上线）

1. **allowlist 语义提示**：显式 `domains` 仅含 API 域时，前端域（如 `www`）上的同域 fetch 会被丢弃。建议在 UI 文案提示"需列出所有承载接口的域名"，或在文档说明。
2. **`storage_state` 返回未消费**：登录态已固化但未回灌后续阶段（当前单次扫描无需复用，记录即可）。
3. **凭据经 Celery broker（Redis）明文**：`api_credentials` 作为 task args 落 Redis，与"不落 DB 明文"一致但 broker 仍可见。如需更强，可改 Redis ACL / 任务内临时取 `Environment.variables`。
4. **重跑丢凭据**：`run_phase1` 重入时 `api_credentials` 来自 task args，若原 task 已消费则重跑无凭据（仅收公开接口）。符合 idempotent + best-effort 设计。
5. **重跑不重分析**：`skip_existing` 命中时 `api_ids=[]` → `analyze_api_requests([])` 直接返回，已分析接口不二次分析。符合幂等设计。

## 测试
- `apps/ui_automation/tests_traffic_capture.py`：11 测试全绿（6 helper + 6 域名过滤含 1 新增 string 容错）。
- 受影响 3 app 共 160 测试 OK（无回归）。
