# TestHub 第二轮 Code Review 修复 · 统一验收报告

- 日期：2026-11-18
- 范围：4 个 P0 + 10 个 P1 + P2 若干，分四批次实施；收尾后又按授权重扫了此前被安全审批拦下的代码段，并补齐卡死心跳巡检
- 结论：**后端全量测试 1361 通过 / 0 error / 0 failure / 1 skipped**，前端 build 通过，四项迁移已应用

---

## 一、质量门

| 门禁 | 命令 | 结果 |
|---|---|---|
| 后端全量测试 | `manage.py test --settings=backend.settings` | **1361 ran / OK (skipped=1)**，日志 `logs/test_full_1118f.log` |
| 系统检查 | `manage.py check` | 0 issues |
| 迁移一致性 | `makemigrations --check --dry-run` | No changes detected |
| 迁移应用 | `manage.py migrate` | 4 项全部 `[X]`（含心跳字段 0005） |
| 前端构建 | `vite build` | exit 0 |

> 基线对比：修复前 1340 ran / 7 errors / 1 skipped。当前 1361 ran（净 +21 条测试）/ 0 error。

---

## 二、批次交付

### 批次 1 — 前端交互（P0-1）

| 项 | 落地 |
|---|---|
| 轮询冻结（切走标签页后详情页卡住不动） | `PipelineDetail.vue` 加 `visibilitychange` 暂停/恢复；`startPolling` 防重入；路由 id 变化时停旧轮询重建 |
| 完成态无报告时无限轮询 | `pollExecution` 改宽限轮询（有限次后停止），报告存 ref 供点击打开 |
| 状态枚举前后端不一致 | `api/pipeline.js` 统一 `ACTIVE_STATUSES`（含 `browser_exploring`/`generating_ui_cases`/`queued`）+ `isActiveStatus()`；List/Detail 删除各自本地实现 |
| 缺取消能力 | 新增 `cancelPipelineRun()` + 详情页取消按钮 + i18n（中/英） |
| 重复提交/重复点击 | `handleRetry`/`handleDelete` 用 pending Set 防重（确认框通过后才置位），按钮绑 loading |
| 阶段条缺 Stage 3.5 | `ALL_STAGES` 补 `generating_ui_cases`（仅 UI 自动化启用时显示）+ 中英文案 |

### 批次 2 — 后端核心正确性（P0-2 / P0-3 / P0-6 / P1）

| 项 | 落地 |
|---|---|
| P0-2 接口分析失败被静默降级 | `api_testing/services.py` 重写 `analyze_api_requests`：同步重试客户端（403/429/5xx + 退避 + Retry-After）；失败**不再覆盖** description，改为独立状态标记；返回 `{analyzed, failed, skipped, reason, usage}`。`pipeline/services.py` Stage 4 依返回值 fail-hard（`_fail_run`） |
| P0-3 同一 role 多条启用配置 | 模型加部分唯一索引 `uniq_aimodelconfig_active_per_role`（迁移 0009 + RunPython 去重）；`views.enable` / `serializers.create|update` 事务内互斥 |
| P0-3 探索 LLM 优先级反了 | `browser_explore._resolve_explore_llm_config_sync` 定为唯一权威实现（`AIModelConfig role=browser_use_text` 优先，`AIServiceConfig` 回退）；`_build_agent_llm` 经 `sync_to_async` 复用，不再两套逻辑 |
| P0-6 token 统计 439 条告警 | 根因：pydantic v2 `ChatInvokeUsage` 缺 `prompt_cached_tokens` 等必填字段 → `TokenUsageEntry` 校验失败。新增 `_normalize_chat_usage()`，两处 `add_usage` 调用点先归一化 |
| `AIServiceConfig.api_key` 明文 | 改 `EncryptedCharField(max_length=500)`（迁移 0011，存量明文先 `decrypt_value` 试探再加密） |
| 403 不可重试 | `ui_automation/self_heal.py` 把 403 并入可重试集（网关饱和返回 403） |

### 批次 3 — 并发与清理（P0-4 / P0-5 / P1）

| 项 | 落地 |
|---|---|
| P0-4 retry 并发重复派发 | `views.retry` 改条件 UPDATE 原子占位（`status=queued`，受影响行数 0 → 400）；清理与状态重置同事务。SQLite 下 `select_for_update` 无效，故用行数判定 |
| P0-5 无法终止运行中的 run | 新增 `cancel` action：条件更新 `artifacts.cancel_requested` + status=failed + stage_log 留痕；`services` 新增 `PipelineCancelled` 与 `_check_cancelled`，在 6 个阶段边界拦截 |
| 状态机缺 queued | `PipelineRun.STATUS_CHOICES` 加 `queued`（迁移 0004），与前端枚举对齐 |
| tasks 入口报 7 次错 | run 不存在时 no-op 返回；失败兜底改条件更新，不覆盖已重试/已完成的 run |
| 清理逻辑误删被引用元素 | `clear_pipeline_artifacts` 去掉「referenced 孤儿判定」，严格按 artifacts 记录的 ID 删；整段加 try/except 容错 |
| 生成任务复用丢配置 | `_get_or_create_generation_task` 复用任务时回写最新 writer 模型/提示词配置外键 |
| 探索 0 产出仍放行 | `_assert_explore_yielded` 收紧豁免：有接口站点但 0 请求不再放行 |

### 批次 4 — 测试与文档（P0-7）

| 项 | 落地 |
|---|---|
| 死代码测试（测 `_adopt_to_ui_cases`，函数已不存在） | 换为活函数 `_adopt_to_testcases_with_steps` 的 3 条测试 |
| 测试假绿 | 新增：retry 原子占位拒绝二次调用、cancel 置旗标、接口分析 403 重试、失败不覆盖 description、fail-hard 两条、token 归一化、配置互斥 2 条 |
| 语义变更断言未同步 | created→queued、元素清理不再保留被引用元素、STATUS_CHOICES 列表 |
| 文档口径 | `PITFALLS.md` 修正阶段清单/token 位点/max_tokens/探索 LLM 优先级/行号；`MEMORY.md` 基线更新 |
| 真实库错误状态 | `AIExecutionRecord(id=7)` status `passed`→`failed`，logs 追加纠正说明（原状态、原因、时间），未删任何数据 |

---

## 三、本轮新发现并修掉的 10 个红测试

| 类别 | 数量 | 根因 | 修法 |
|---|---|---|---|
| `tests_browser_explore` | 4 | `analyze_api_requests` 被裸 mock 成 MagicMock，run_phase1 现在按契约读 `failed/skipped` → 误判失败（**本轮引入**） | 模块级 `ANALYZE_OK` 常量，5 处 patch 全部带 `return_value` |
| `tests_phase2.Phase2ApiScanTests` | 6 | `_fake_har()` 的 `page_snapshots` 没有 `elements` → UI 生成阶段判「无可交互元素」返回 0 条 → Stage 3.5 fail-hard（**基线存量**） | fixture 补 `elements`；同类 patch 统一带 `ANALYZE_OK` |
| `test_models.test_all_model_types` | 1 | 循环里同 role 连建多条 `is_active=True`，撞新增唯一索引（**本轮引入**） | 创建时传 `is_active=False`（该测试只校验 model_type） |

---

## 四、迁移影响面（已应用）

| 迁移 | 内容 | 真实库影响 |
|---|---|---|
| `pipeline.0004` | status 加 `queued` | 仅 choices，无 DDL 数据影响 |
| `api_testing.0011` | `api_key` → `EncryptedCharField(500)` | `AIServiceConfig` 表 **0 行** |
| `requirement_analysis.0009` | 部分唯一索引 + 存量去重 | 同 role 重复 active **0 条**，去重为空操作 |
| `pipeline.0005` | 加 `last_heartbeat`（nullable + 索引）+ status choices 顺序 | 加可空列，存量行心跳为 NULL（走 created_at 回退判据），无数据丢失 |

---

## 五、第二轮重扫：此前被安全审批拦下、未逐行核对的代码段

首次验收时 `services.py` 1340-1448 等含凭据样式的区段读取被拦，只做了「能读到的地方」。
授权后逐行重扫，确认并修掉 3 处**此前完全没改到**的问题（都在 `run_phase1`）：

| # | 问题 | 后果 | 修法 |
|---|---|---|---|
| 1 | `ui_case_ids` 只在 `if api_scan_cfg.get('enabled')` 分支内赋值，收尾日志 `len(ui_case_ids)` 在分支外 | **api_scan 未启用的流水线走到收尾必抛 NameError**，整条 run 失败 | 函数开头统一 `ui_case_ids = []` 初始化 |
| 2 | UI 用例生成失败时 `raise RuntimeError(f'UI 用例生成失败：{exc}')`，而 `exc` 自身已带同前缀 | 前端/日志出现「UI 用例生成失败：UI 用例生成失败：…」双前缀 | 改 `raise RuntimeError(str(exc))` |
| 3 | Stage 4 直接调 `analyze_api_requests`，无 try/except；其余阶段（探索/swagger/UI 生成）都有兜底 | 配置解析、DB 写入等意外异常冒出时，run **停在 `api_analyzing` 且无 error_message** | 包 try/except → `_fail_run(run,'api_analyzing',…)` + re-raise |

### 同轮补齐的测试（+5 条，累计 1350）

| 测试 | 覆盖 |
|---|---|
| `Phase1WithoutApiScanTests.test_completes_without_api_scan` | api_scan 关闭的完整路径（**已用「临时回退修复」验证过：去掉修复该用例必红**） |
| `Phase2ApiScanTests.test_analyze_unexpected_exception_fails_run` | 接口分析异常注入 → status=failed / failed_stage=api_analyzing |
| `ExploreYieldAssertTests.test_api_site_zero_requests_with_snapshots_fails` | 有接口站点但 0 请求 + 有页面快照 → 不再被快照豁免（P1-2） |
| `ExploreYieldAssertTests.test_page_site_only_snapshots_passes` | 只有页面站快照 → 告警放行 |
| `ExploreYieldAssertTests.test_nothing_collected_fails` | 请求与快照全 0 → fail-hard |

---

## 六、卡死心跳巡检（本轮新增实施）

原计划留到后续的「僵尸回收」已补齐。**问题**：worker 崩溃 / 被强杀 / 机器重启后，
run 会永久停在运行态——前端一直显示"执行中"，用户既不能重跑（状态非法）也不能终止。

| 组成 | 实现 |
|---|---|
| 数据模型 | `PipelineRun.last_heartbeat`（nullable + 索引，迁移 `0005`）；新增 `STATUS_RUNNING`（6 个运行态元组）/`STATUS_PENDING='queued'`/`STATUS_FAILED` 常量 |
| 心跳写入 | ① `_check_cancelled()` 在每个阶段边界刷新（顺带检查取消标志）；② UI 用例逐页生成循环内刷新（多页面站点串行调 LLM 可能远超阈值）；③ `retry` 入队时刷新 |
| 僵尸判定 | 扩展 `mark_zombie_runs` 增加 `pipeline` 模块：兼容多运行态（`status__in`）、完成时间字段 `completed_at`、判死后写 `artifacts.failed_stage` 让前端步骤条定位、`queued` 作为 pending 判据 |
| 自动调度 | 挂在 `run_all_scheduled_tasks` 的维护作业里，**每 5 分钟**跑一次（`MARK_ZOMBIE_RUNS_ENABLED` 默认 True），不需要新增进程 |
| 误判防护 | pending 判据对流水线改用 `last_heartbeat` 而非 `created_at`——否则重跑一条三天前创建的 run，刚入队就会被立刻判死（该隐患在实施中自查发现并修掉） |

判定阈值：运行态 30 分钟无心跳 → failed；`queued` 60 分钟未被领取 → failed
（文案指向检查 Celery worker）。默认 dry-run，仅维护作业带 `--yes`。

### 同批新增测试（+11）

| 测试 | 覆盖 |
|---|---|
| `MarkZombiePipelineTests` × 7 | 心跳过期判死（含 failed_stage/completed_at）；**6 个运行态全覆盖**；心跳新鲜不动；旧 created_at + 新心跳的 queued 不误判；queued 超时判死；completed 不动；dry-run 不改 |
| `PipelineHeartbeatTests` × 3 | `_check_cancelled` 刷心跳；命中取消标志时也先刷；`STATUS_RUNNING` 与 choices 同步且不含终态 |
| `test_retry_sets_heartbeat_so_pending_is_not_misjudged` | retry 必刷心跳（否则 pending 判据误判） |

---

## 七、遗留（仍未处理）

1. **阶段级幂等缺口**：`created`/`queued` 未纳入任务幂等守卫——纳入会破坏断点续跑与 20+ 测试，经确认**维持现状**。
2. `debug_scripts/_cleanup_temp.py` 已按要求删除。
3. 未 commit / 未 push。
