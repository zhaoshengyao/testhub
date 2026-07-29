# AI 测试全链路自动化流水线 — Phase 2 详细设计 v2.3 复审报告

> 复审对象：`docs/AI流水线_Phase2详细设计.md`（v2.3，2026-07-24）
> 复审依据：v2.2 复审报告 `AI流水线_Phase2_v22设计复审.md` 的 11 项问题 + 真实源码交叉核验
> 交叉核验文件：
> - `apps/api_testing/importers/base.py`（282 行，BaseImporter 契约）
> - `apps/api_testing/models.py`（ApiRequest 字段，grep 确认无 `auth_dep`）
> - `apps/pipeline/services.py`（307 行，run_phase1 状态机）
> 复审日期：2026-07-22

---

## 0. 复审结论

**设计判定：PASS（可定稿进入实现）**

- v2.2 复审提出的 **11 项问题（P1-1、P1-2、P2-1~5、P3-1~3、D1）全部在 v2.3 中正确订正**，且每一项均经真实源码契约交叉验证，订正方向与代码事实一致。
- 设计自身未引入承重逻辑缺陷；接口/落库/状态机三处最易错的契约（importer 签名、`request_type` 硬编码、completed 位置）均已对齐真实代码。
- **2 项需在编码首日解决**（1×P1 实现衔接风险 + 1×P2 文档口径矛盾），不阻塞设计定稿，但必须进实现 Checklist，否则会导致 Stage 4-6 变死代码或明文密码落库。

---

## 一、v2.2 问题订正核验（逐条对照真实代码）

| 编号 | 原问题 | v2.3 处置位置 | 真实代码交叉验证 | 结论 |
|------|--------|---------------|------------------|------|
| **P1-1** | `auth_dep` 字段在 `ApiRequest` 模型中不存在，原伪代码写回会 `FieldError` | §五 docstring 移除 `auth_dep`；§五行 244 patch 显式剔除 `auth_dep`，语义并入 `description`（「[需登录态]」）/ `extractors` | `grep auth_dep apps/api_testing` **无匹配**，确认模型与序列化器均不含该字段，零迁移正确 | ✅ 订正正确 |
| **P1-2** | `completed` 状态机错乱：原 reviewing 处即置 completed，api 阶段永远排在其后导致状态回退/卡死 | §7.2 状态机新增 `api_scanning→api_importing→api_analyzing→completed`；§7.3 行 360-365 把「统一收尾 completed」写在 api 阶段之后 | `services.py:298-303` 确实硬编码 `status='completed'`（已确认），v2.3「下移」修复方向正确 | ✅ 订正正确（**实现衔接见 §二 P1-imp**） |
| **P2-1** | websocket 采集口径不统一，会生成假的 HTTP 用例 | §3.2 行 128 默认排除 ws（仅 `_looks_like_api` 命中 API 网关才收）；§四行 205 过滤说明 | `base.py:48` `ImportItem.to_api_request_data` 硬编码 `"request_type": "HTTP"` —— 收 ws 确会生成非法用例，排除策略正确 | ✅ 订正正确 |
| **P2-2** | `_looks_like_api` 未显式定义，审查者无法判断兜底逻辑 | §3.2 行 117-123 显式定义函数（urlparse + `/api/`、`/rest/`、`/graphql`、`/v1~3/`） | 纯设计层新增，逻辑自洽 | ✅ 订正正确 |
| **P2-3** | `main_domain` 死变量（未被任何过滤使用） | §7.3 `options={}`（行 340），删去 `main_domain` 及相关拼接 | 原死变量已彻底移除，域名过滤移交采集器侧 | ✅ 订正正确 |
| **P2-4** | api 阶段 Stage5 落库无事务包裹，异常会留孤儿 | §7.3 行 342 `with transaction.atomic():` 包裹 `import_data` | `services.py:10` 已 `from django.db import transaction`，可用 | ✅ 订正正确 |
| **P2-5** | `api_project_id` 仅必填校验，误填/越权 id 运行时才炸 | §7.1 行 296 serializer `validate` 加存在性「且」可见性校验 `Q(owner=request.user) \| Q(members=request.user)`；§八 serializers 行同步 | 与 Phase 1 `project_id` 校验对齐，逻辑正确 | ✅ 订正正确 |
| **P3-1** | 集合命名用 `run.name` 会导致同名运行合并 + `skip_existing` 全跳过 | §7.3 行 331 集合名改 `f"接口扫描-{run.id}"`（每次运行独立集合） | `run.id` 唯一，避免误合并，正确 | ✅ 订正正确 |
| **P3-2** | `api_key` 为空也发起 LLM 调用；LLM 异常未兜底 | §五行 229 `if not cfg or not cfg.api_key: return`；行 233-248 `try/except`，失败仅留「[AI 分析失败，待手动补全]」 | 自写 `requests.post` 调用模式与 `AIServiceConfigViewSet` 内联模式一致，兜底正确 | ✅ 订正正确 |
| **P3-3** | `ApiCollection.objects.filter(name=...).first()` 因 name 截断可能查不到，拿到 `None` 后建重复集合 | §四行 196 / §7.3 行 346 改用 `collection = importer.collection` | `base.py:141` `_get_or_create_collection` 返回 `self.collection` 且构造时已填充，取真实 id 可靠 | ✅ 订正正确 |
| **D1** | 登录选择器策略缺失，MVP 不可落地 | §3.2 行 135-140 显式化三档优先级（instruction 结构化提示 > 占位符/标签启发式 > 常见 id/class），失败不阻断 | best-effort 策略自洽，与 §十一「登录失败」风险缓解一致 | ✅ 订正正确 |

**小结**：11/11 项订正经真实代码验证均成立，无「假修复」（即文档改了但代码契约不支持）情形。

---

## 二、v2.3 复审新发现的问题

### P1-imp（实现风险，阻塞正确落地）— 必须进实现首日清单

**§7.3 伪代码与 `services.py:298-303` 的衔接错位。**

经读取真实 `run_phase1`（`services.py:221-307`），末尾结构为：
```
285   # Stage 3 评审...
298   # ── 完成 ──
299   run.status = 'completed'
300   run.current_stage = '已完成'
301   run.progress = 100
302   run.completed_at = timezone.now()
303   run.save()
305   logger.info(...)
306   return run        # ← 函数唯一 return
```
v2.3 的 §7.3 伪代码（Stage 4-6 + 新 completed 块）意图「追加在 `run_phase1` 末尾」，但这与现有结构有三种错误实现可能：

1. **仅 append 在 `return run`（306）之后** → Stage 4-6 成为死代码（不可达），api 阶段永不执行 ❌
2. **append 在 298-303 之后、306 之前** → 先 `completed`（进度 100），再 `api_scanning`（进度回退 80）→ 状态抖动 + 进度倒退，虽最终能跑完但 `artifacts.api_*` 在第二次 completed 前写入、表象异常 ❌
3. **正确做法（设计本意）**：**删除 `services.py:298-303` 旧 completed 块**，将 §7.3 的 Stage 4-6 + 新统一 completed 块插入该位置，保留 306 的 `return run`。

→ 设计叙述（§7.3 行 360 注释「原 reviewing 处的 completed 逻辑下移至此」）已隐含「删除旧块」，但**未以明确的「实现步骤」写出「删除 298-303」**，实现者极易误判为「追加」。此条必须写进实现 Checklist 第 1 项（强制）。

---

### P2-doc（文档自相矛盾）— 安全口径冲突

**§7.1 把 `account`/`password` 列进持久化 `input_config`，与 §六 的安全声明直接矛盾。**

- §六 行 258 明确：「`account/password` 仅传入 `capture_traffic` 驱动登录，**不写入 `PipelineRun.input_config` 明文**」。
- §7.1 行 282-291 的 `input_config` JSON 示例中，`api_scan` 对象**内含** `"account": "testuser"`、`"password": "******"`（行 284-286）。

`input_config` 是 `PipelineRun` 的持久化 JSONField，若按 §7.1 示例实现，`account/password` 会被原样存库（明文密码落 JSONField），**直接违背 §六 的设计承诺**，也与 §1.1「`api_password` 不落明文」约定冲突。

→ 修复建议（二选一，建议前者并同步改文档）：
1. 明确 `account/password` 为**运行时入参**（创建 `PipelineRun` 时不进 `input_config`，而是触发运行时单独传参/临时态），§7.1 示例移除这两项或标注「运行时传参，持久化前剥离」；
2. 若必须随 run 配置走，则在 serializer `validate` 中显式 `pop` 掉 `account/password` 再存 `input_config`，并在文档标注已剥离。

此条不阻塞设计定稿，但**实现前必须与用户确认口径**，否则会出现「文档说安全、代码存明文」的合规缺口。

---

### P3-nit（实现前小修，不阻塞）

- **P3-a** §四 行 162 示例 `pages[0].title = "接口扫描-<项目名>"` 与 §7.3 行 331 实际 `f"接口扫描-{run.id}"` 不一致；建议示例改为 `接口扫描-{run.id}` 或注明「占位，实际用 run.id」。
- **P3-b** §7.3 行 328 将整个 `api_cfg` 作为 `options` 传给 `capture_traffic`，混入 `account/password/target_url` 等非 options 键；建议传过滤后的 dict（仅 `max_depth/max_requests/domains/mode/timeout`），避免采集器误读。
- **P3-c** §7.3 伪代码（行 364）使用 `timezone.now()`，但未在该片段 import；补充 `from django.utils import timezone` 或注明函数顶部已 import。
- **P3-d** §3.1 返回 `storage_state` 但 §7.3 MVP 流程未消费；若本期不跨阶段复用，建议文档标注「预留，MVP 不消费」，以免实现者误以为漏用。
- **P3-e** §五 行 228 复用 `role='description'` 驱动「接口分析」LLM，功能可行；但建议新增专用 role（如 `api_analysis`）隔离配置，避免与「用例描述生成」共用同一 API key/模型影响效果。
- **P3-f** `run.artifacts.update(...)`（行 353-358）依赖末尾 `run.save()`（行 365）持久化；需确认 `artifacts` 为 JSONField 且默认 `{}`，否则首次写会 `TypeError`。实现时加默认值/断言。

---

## 三、实现前必做 Checklist（编码首日）

| # | 级别 | 动作 |
|---|------|------|
| 1 | **强制** | `services.py` **删除 298-303 旧 completed 块**，将 §7.3 Stage 4-6 + 新统一 completed 块插入其位，保留 306 `return run`（对应 §二 P1-imp） |
| 2 | **强制** | 与用户确认 `account/password` 落库口径，实现侧对 `input_config` 做运行时剥离或移出持久化 schema（对应 §二 P2-doc 与 §六 对齐） |
| 3 | P3 | 按 P3-a~f 修正文档示例与伪代码 import/默认值细节 |
| 4 | 顺序 | 落库顺序遵循 §十三：traffic_capture → run_phase1 串联 → analyze_api_requests → 前端表单，mock 外部依赖先跑通编排 |
| 5 | 测试 | 新增测试覆盖：① 幂等（重入不重复建 `ApiRequest`）② `api_project_id` 越权校验 ③ `analyze_api_requests` 失败不阻断 ④ 旧 completed 块删除后整体 `completed` 且仅一次 |

---

## 四、总体判定

> **v2.3 设计质量：PASS**
>
> 问题定位准确、修复与真实代码契约一致、未引入承重逻辑缺陷。11/11 项 v2.2 问题全部正确订正并经验证。唯一承重风险在实现衔接（P1-imp：必须删除旧 completed 块）与一处安全口径自相矛盾（P2-doc：account/password 落库），二者均可在编码首日解决，**不阻塞设计定稿**。
>
> **建议**：定稿 v2.3，进入 Phase 2 编码实现；实现时严格按 §三 Checklist 第 1、2 项操作。
