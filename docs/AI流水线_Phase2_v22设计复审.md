# AI 流水线 Phase 2 详细设计 v2.2 — 复审报告

> 复审对象：`docs/AI流水线_Phase2详细设计.md`（v2.2，浏览器驱动抓包 + §7.0 集成断点订正版）
> 复审日期：2026-07-24
> 方法：独立挑刺。逐项对照真实源码（`apps/api_testing/importers/*`、`apps/api_testing/models.py`、`apps/pipeline/services.py`、`frontend/.../InterfaceManagement.vue`、`frontend/.../api-testing.js`）核验承重调用，不自己写自己信。
> 范围：聚焦 v2.2 **新增/订正**的内容（集成断点、api_project_id 落库、编排伪代码、前端深链），并对 v2.1 已修的承重调用做交叉回归确认。

---

## 一、交叉回归：v2.1 已修项 + v2.2 新增关键假设 — 核验结果

| 设计断言 | 真实源码 | 结论 |
|---------|---------|------|
| 集合名取自 `har['log']['pages'][0]['title']` | `har.py:21-30` `parse()` 读 `pages[0].title` → `options.setdefault('default_collection_name', title)`；`base.py:139-147` `_get_or_create_collection` 用该值 | ✅ **正确**（此前怀疑 base.py 不看 pages，实际 HarImporter 在 parse 阶段注入，释疑） |
| `HarImporter(project, collection=None, created_by, import_mode, options)` 构造器 | `har.py:13-15` `__init__(*args,**kwargs)` 透传；`base.py:120-127` 签名一致 | ✅ **正确** |
| `import_data(self, data)` 只收 data | `base.py:160` 签名证实 | ✅ **正确** |
| `result.items` 为 `[{id,name,method,url}]` | `base.py:183-190` | ✅ **正确**（`it['id']` 可用） |
| `import_mode='skip_existing'` 去重 | `base.py:174` | ✅ **正确** |
| `AIServiceConfig` 角色含 `description`/`naming`/`doc_extractor`/`mock_data` | `models.py:620-625` `ROLE_CHOICES` 证实四者都在 | ✅ **正确** |
| `AIServiceConfig` 有 `api_key/base_url/model_name/temperature` | `models.py:627-635` | ✅ **正确** |
| 前端 `getApiProjects()` 存在 | `api-testing.js:91` | ✅ **正确** |
| `InterfaceManagement.vue` 当前不读 URL 参数 | grep 仅命中 `selectedProject`/`onMounted`/`watch`，无 `route.query`/`useRoute` | ✅ **正确**（文档提出的深链改动是新增，方向对） |
| 接口自动化页按 `ApiProject.id` 过滤请求 | `InterfaceManagement.vue:1197` `currentProjectId = selectedProject.value`，`loadCollections(projectId)` | ✅ **正确**（落库到正确 ApiProject 即可即插即现） |

**结论**：v2.1 的 3 处 P1 承重调用错误已彻底订正且经源码回归确认；v2.2 新增的「两套 Project 模型」集成方案方向正确、落库目标选择正确。

**但 v2.2 在「编排伪代码」与「AI 写回字段」两处引入了 2 个新的承重 bug，以及若干 P2/P3 遗漏。**

---

## 二、P1 承重问题（照实现即崩 / 状态错乱）

### P1-1 `auth_dep` 字段在 `ApiRequest` 模型中不存在
- **设计位置**：§5 `analyze_api_requests` 写回字段含 `auth_dep: 标注是否依赖登录态`。
- **真实代码**：`ApiRequest` 字段（`models.py:83-102`）仅含 `collection/name/description/request_type/method/url/headers/params/body/auth/pre_request_script/post_request_script/assertions/extractors/response_schema/order/created_by/created_at/updated_at`，**无 `auth_dep`**。
- **后果**：`ApiRequest.objects.filter(id=...).update(**item['patch'])` 若 patch 含 `auth_dep` → `django.core.exceptions.FieldError: Unknown field(s) (auth_dep) for ApiRequest`。
- **修正**：二选一，建议①（不改模型、零迁移）：把「鉴权依赖」语义并入既有字段——
  - 写回时 `description` 追加 `「[需登录态]」` 标记；或
  - 用 `extractors`（JSONField list，语义是"响应提取规则"，可承载"依赖登录 header"标记）或 `response_schema`（dict）承载；
  - 或方案②（更干净但需迁移）：`ApiRequest` 加 `auth_dep = models.BooleanField(default=False)` 并在 `analyze_api_requests` 写回。
  - 文档 §5 必须明确选择其一，否则实现者会直接 `FieldError`。

### P1-2 `run_phase1` 的 `completed` 状态机位置与 §7.3 追加逻辑冲突
- **设计位置**：§7.3「推荐在 `run_phase1` 末尾追加 Stage 4-6」；伪代码 Stage 6 之后只 `run.artifacts.update(...)`，**没有再设置 `status='completed'`/`completed_at`**。
- **真实代码**：`run_phase1`（`services.py:298-303`）在 reviewing 之后、**return 之前**硬写了：
  ```python
  run.status = 'completed'
  run.current_stage = '已完成'
  run.progress = 100
  run.completed_at = timezone.now()
  run.save()
  ```
- **后果（状态机错乱）**：若字面「在末尾追加」，存在两种坏结果——
  1. 插在 `services.py:303` 之后、`return` 之前：先 `completed`(303) → Stage4 `api_scanning` 覆盖 → **最终状态永远停在 `api_analyzing`**（§7.3 伪代码 Stage6 后无 completed），`completed_at` 为空，前端看成"卡在接口分析中"；
  2. 插在 `services.py:298` 之前（reviewing 块内）：结构侵入大，且伪代码未给出此种写法，实现者无从下手。
- **修正**：§7.3 必须明示——
  ```python
  # 原 completed 逻辑改为条件收尾：
  if cfg.get('api_scan', {}).get('enabled'):
      # ... Stage 4-6（api 阶段）...
      pass
  # ↓ 统一收尾（放在 api 阶段之后）
  run.status = 'completed'
  run.current_stage = '已完成'
  run.progress = 100
  run.completed_at = timezone.now()
  run.save()
  ```
  即：**api 阶段插在 reviewing 块之后、统一 completed 收尾之前**；并在伪代码中把 completed 收尾显式写出（不要留"原逻辑不变"的模糊表述）。

---

## 三、P2 级问题（逻辑矛盾 / 遗漏 / 健壮性）

### P2-1 websocket 收口口径前后矛盾
- **设计位置**：§3.2 第 117 行 `on_request` 判断 `rt in ('xhr','fetch','websocket') or _looks_like_api(req.url)`（**收 websocket**）；但 §四末尾、§十一 明确「**只收 xhr/fetch，不收 websocket**（importer `request_type` 硬编码 HTTP，P2-5）」。
- **后果**：采集器把 websocket 收进 HAR，而落库侧 `HarImporter` 对 ws 请求生成的 `ImportItem`（`request_type` 硬编码 `HTTP`）会落成一堆假的 HTTP 用例，污染数据。
- **修正**：统一为「采集器侧即排除 websocket」，§3.2 改为 `rt in ('xhr','fetch') or (rt=='websocket' and _looks_like_api(req.url))` 并注释「ws 仅在明确像 API 网关时才收，默认排除」；或直接在 `_to_har_entry` 跳过 ws。

### P2-2 `_looks_like_api` 是未定义符号
- **设计位置**：§3.2 第 117 行引用 `_looks_like_api(req.url)`，但全文**未定义该函数**。
- **后果**：采集器实现时无此符号 → `NameError`。属于设计"伪代码引用了未声明辅助函数"。
- **修正**：在 §三 显式定义，例如：
  ```python
  def _looks_like_api(url: str) -> bool:
      p = urlparse(url)
      path = (p.path or '').lower()
      return '/api/' in path or any(seg in path for seg in ('/rest/', '/graphql', '/v1/', '/v2/', '/v3/'))
  ```

### P2-3 `main_domain` 死变量
- **设计位置**：§7.3 第 299 行 `main_domain = (api_cfg.get('domains') or [urlparse(api_cfg['target_url']).hostname])[0]`，但后续**从未使用**（下一行直接 `capture_traffic_sync`）。
- **后果**：遗留死代码；暗示"曾想用它过滤但改到采集器侧后忘了删"，易误导实现者以为此处有过滤语义。
- **修正**：删除该两行；若确需把主域传给采集器，应显式传入 `capture_traffic_sync(..., main_domain=main_domain)` 并在采集器按精确 hostname 过滤。

### P2-4 api 阶段未包 `transaction.atomic()`（与文档自称"沿用 P2-6"矛盾）
- **设计位置**：§7.3 开头自称「事务包裹、幂等+事务沿用 Phase 1 已落地的 P1-1/P2-6 模式」，但伪代码 Stage 5（落库）**没有 `with transaction.atomic():`**，而 Phase 1 的 Stage 2/3 各自包了（复审 P2-6 已修，`services.py:294` 等）。
- **后果**：若 Stage 5 `import_data` 中途异常（部分 ApiRequest 已建），或 Stage 6 失败，会留"半完成"数据且无回滚；与"沿用 P2-6"自相矛盾。
- **修正**：Stage 5 包 `transaction.atomic()`；并明确"api 阶段整体失败时，已建 ApiRequest 由 `skip_existing` 幂等兜底（重入不重复），但 analysis 需可重跑"。

### P2-5 `api_project_id` 仅"必填"校验不足
- **设计位置**：§八/§7.1 称"serializer 增加 `api_scan` 字段校验（含 `api_project_id` 必填校验）"。
- **真实代码参照**：Phase 1 的 `project_id`（通用 `Project`）在 `PipelineRunCreateSerializer` 如何校验？若仅必填、不校验"该 ApiProject 存在且属于当前用户可见（owner/members）"，则恶意/误填 id 会在运行时 `ApiProject.objects.get(id=...)` 抛 `DoesNotExist`（§7.3:298），或越权写入他人项目。
- **修正**：serializer `validate` 中 `ApiProject.objects.filter(id=api_project_id, ...)` 校验存在性 + 可见性（owner=request.user 或 members 包含），否则 `ValidationError`。与 Phase 1 `project_id` 校验对齐（若 Phase 1 也漏了，一并补）。

---

## 四、P3 级问题（边界 / 健壮性细节）

### P3-1 集合命名用 `run.name` → 同名运行合并集合 + 去重跳过
- §7.3 集合名 `f"接口扫描-{run.name}"`。用户两次运行同名 pipeline（或重入幂等重试）→ `skip_existing` 会把全部请求判为重复 → **第二次 import 0 条**，且请求混在同一集合。
- **建议**：命名用 `run.id` 保证每次独立集合（`f"接口扫描-{run.id}"`），并在文档说明"幂等语义=同 run 重入不重复，不同 run 独立集合"。或保留 `run.name` 但文档明示"同名运行会累积/去重"的取舍。

### P3-2 `AIServiceConfig` 仅校验 `cfg` 存在，未校验 `api_key` 非空
- §5 `if not cfg: return` 之后直接 `requests.post(..., headers={"Authorization": f"Bearer {cfg.api_key}"})`。若 `cfg` 存在但 `api_key` 为空 → 401，且异常未捕获（§五说"LLM 调用失败不阻断主流程"但代码无 try）。
- **修正**：`if not cfg or not cfg.api_key: return`；整段 `requests.post` 包 `try/except`，失败仅留"未分析"标记（与 §十一 一致）。

### P3-3 集合名超 200 字符截断 → 深链 `collectionId=None`
- `ApiCollection.name` `max_length=200`（`models.py:45`）。若 `run.name` 很长，`import_data` 的 `get_or_create` 用**截断后**的名字建集合，而 §7.3:321 `ApiCollection.objects.filter(name=f"接口扫描-{run.name}").first()` 用**完整**名 → 查不到 → `collection=None` → `artifacts.api_collection_id=None` → 前端深链只能定位项目、看不到集合。
- **修正**：取回集合 id 的方式改为用 `result` 反查，或在 `import_data` 后从 `importer.collection`（已 get_or_create）直接拿 id，而非再 filter 一遍；或集合名截断后两边统一用截断值。

---

## 五、实现前必须澄清的 1 个设计决策（非 bug，但阻塞实现）

**决策点 D1：登录表单选择器策略**
- §3.2 / §6 说"用选择器 / `get_by_placeholder` 填账号密码、点登录按钮"，但**未定义选择器来源**。真实站点登录表单千变万化，纯启发式不可靠。
- §11 已承认"登录失败 → `login_detected=False` 仍收公开接口"。建议文档在 §三 显式写明：**MVP 登录为 best-effort**——优先 `instruction` 里的人工指定选择器（如 `{"username_sel":"#user","password_sel":"#pwd","submit_sel":".btn-login"}`），其次占位符启发式；失败不阻断抓取公开接口。这决定 `capture_traffic` 的入参结构（§3.1 `instruction` 需承载选择器提示）。

---

## 六、修正优先级

1. **P1-1** `auth_dep` 字段不存在 → 选方案①（并入 description/extractors）或②（加字段），§5 显式定
2. **P1-2** `completed` 状态机 → §7.3 把统一收尾 completed 写在 api 阶段之后并示出
3. **P2-1** websocket 口径统一（采集器侧排除）
4. **P2-2** 定义 `_looks_like_api`
5. **P2-3** 删除 `main_domain` 死变量
6. **P2-4** api 阶段 `transaction.atomic()`
7. **P2-5** `api_project_id` 存在性 + 可见性校验
8. **P3-1** 集合命名用 `run.id`（或明示取舍）
9. **P3-2** `api_key` 非空校验 + try 包裹
10. **P3-3** 用 `importer.collection` 取真实 id，避免截断查不到
11. **D1** 登录选择器策略显式化

> 安全类（凭据明文、Environment.variables 未加密、SSRF）按用户要求不阻塞，维持 §六/§十一 记录。
