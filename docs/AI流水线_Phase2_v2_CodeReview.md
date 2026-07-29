# AI 流水线 Phase 2 详细设计 v2 —— 二次复审报告

> 复审对象：`docs/AI流水线_Phase2详细设计.md`（v2 浏览器驱动抓包版）
> 复审方法：逐条把设计里"承重调用"对齐到真实源码（`apps/api_testing/importers/base.py`、`har.py`、`__init__.py`、`apps/api_testing/models.py`、`apps/api_testing/views.py`、`apps/requirement_analysis/models.py`、`services.py`）
> 复审结论：**发现 3 个 P1 级（照着实现会直接 TypeError / 调不到）、4 个 P2 级（语义/副作用/去重）问题**。设计思路正确，但伪代码调用需修正后才能落地。

---

## 一、P1 级（必须修，否则实现即报错）

### P1-1 `import_data` 调用签名完全错误（设计 §7.3、§四）

**设计伪代码（错误）**
```python
importer = get_importer('har')                       # ❌ 返回的是「类」不是实例
preview = importer.preview(har)                     # ❌ 未实例化就调实例方法
result = importer.import_data(
    har,
    project=api_project,                            # ❌ 不是 import_data 的参数
    collection_name=preview.default_collection_name,  # ❌ 不是参数
    created_by=user,                               # ❌ 是构造器参数
)
```

**真实签名（base.py:160）**
```python
class BaseImporter(ABC):
    def __init__(self, project, collection, created_by, import_mode="add", options=None): ...  # base.py:120
    def import_data(self, data: Dict[str, Any]) -> ImportResult: ...                          # base.py:160 只收 data
    def get_importer(import_type) -> type[BaseImporter]: ...                                  # __init__.py:16 返回「类」
```

**正确写法**
```python
from apps.api_testing.importers import get_importer
ImporterCls = get_importer('har')                       # 拿到类
importer = ImporterCls(                                 # 必须实例化
    project=api_project,
    collection=None,                                    # 让 importer 自己 get_or_create
    created_by=user,
    import_mode='skip_existing',                        # 关键：去重（见 P2-4）
    options={'filter_domain': main_domain},              # 见 P2-3
)
result = importer.import_data(har)                     # 只传 har
api_ids = [it['id'] for it in result.items]
```

### P1-2 `generate_test_cases_from_page_content` 是模型方法，不是 services 函数（设计 §五、§一表）

**设计声称**：`apps/requirement_analysis/services.py:905` 有 `generate_test_cases_from_page_content(task, page_content, instruction)`，可把"抓到的请求列表"喂进去。

**事实**：
- `apps/requirement_analysis/services.py` **总共只有 588 行**，该函数**不存在于此文件**；
- 真实位置是 `apps/requirement_analysis/models.py:906` 的 **`TestCaseGenerationTask` 实例方法**：
  ```python
  async def generate_test_cases_from_page_content(self, page_content, instruction, callback=None) -> str
  ```
- 它要求先有一个 `TestCaseGenerationTask` 实例（`self`）。Phase 1 的 `ai_recognition` 路径正是 `task.generate_test_cases_from_page_content(...)` 这么用的。

**对设计的影响**：Phase 2 的"AI 分析补全"**不能**直接复用它（语义是"页面内容→测试用例文本"，不是"请求列表→接口元数据补全"）。应改用 api_testing 自己的 LLM 调用模式（见 P1-3）。

### P1-3 api_testing 没有 `AIService` 类，LLM 调用是 ViewSet 内联 `requests.post`（设计 §五）

**设计声称**：`analyze_api_requests()` "调用 AIServiceConfig 的 doc_extractor/naming/description 角色"。

**事实**：
- `apps/api_testing/` 下**不存在 `class AIService`**（grep 全库无）；
- `AIServiceConfig` 模型（models.py:608）**只有字段，没有调用方法**；
- 真实调用入口是 `AIServiceConfigViewSet` 的各 action，直接 `requests.post(f"{config.base_url}/chat/completions", headers={Authorization: Bearer {api_key}}, json={model, messages, ...})`（views.py:2199 / 2300 / 2372 / 2448 / 2535）。

**正确写法**：`analyze_api_requests()` 内复用同一模式——
```python
def analyze_api_requests(api_request_ids, instruction=""):
    cfg = AIServiceConfig.objects.filter(role='description', is_active=True).order_by('id').first()
    if not cfg: return
    reqs = ApiRequest.objects.filter(id__in=api_request_ids)
    prompt = _build_api_analyze_prompt(reqs, instruction)        # 自写 prompt 组装
    resp = requests.post(
        f"{cfg.base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"},
        json={"model": cfg.model_name, "messages": [{"role":"user","content": prompt}], "temperature": cfg.temperature},
        timeout=120,
    )
    enriched = _parse_api_analyze_json(resp.json())               # 自写 JSON 解析
    for item in enriched:
        ApiRequest.objects.filter(id=item['id']).update(**item['patch'])
```
> 即 `analyze_api_requests` 必须**自写 prompt 组装 + JSON 解析**，而不是"调用某个现成函数"。设计 §五应改为"复用 AIServiceConfig 配置 + 仿 ViewSet 的 requests.post 模式"。

---

## 二、P2 级（语义/副作用/去重）

### P2-1 `preview()` 有 DB 副作用，自动化流水线不应调（设计 §7.3）

`BaseImporter.preview()`（base.py:198）内部也调了 `_get_or_create_collection()`（base.py:209），而该方法用 `ApiCollection.objects.get_or_create(...)`（base.py:143）——**会在预览阶段就把集合写入数据库**。

**影响**：设计 §7.3 先 `importer.preview(har)` 再 `importer.import_data(har)`，会（a）冗余调用、（b）即使后续不导入也建了空集合。

**修正**：自动化流水线（无人工确认环节）**只调 `import_data(har)` 一步到位**，`_get_or_create_collection` 在 `import_data` 内自然完成建集合。

### P2-2 集合名来自 HAR 的 `log.pages[0].title`，不是 `collection_name` 参数（设计 §四/§7.3）

`HarImporter.parse()`（har.py:21-30）把集合名设为 `log.pages[0].title`（默认 `"HAR导入"`），经 `options.setdefault("default_collection_name", ...)` → `_get_or_create_collection`（base.py:142）使用。

**设计错误**：§7.3 传 `collection_name=preview.default_collection_name` 给 `import_data`——`import_data` 根本不认这个 kwarg（见 P1-1）。

**修正**：采集器 `_to_har_entry` 阶段就在 HAR 里写 `log.pages = [{"title": f"接口扫描-{project.name}"}]`，让 importer 自动据此建/复用集合。

### P2-3 `filter_domain` 是子串匹配，且只支持单值（设计 §四/§3.3）

`HarImporter._domain_match()`（har.py:45-48）：`domain.lower() in hostname.lower()`——**子串包含**，不是相等。

**影响**：设计 §3.3 说传 `domains: ["api.example.com"]` 列表。但 importer 的 `filter_domain` 仅单值、子串匹配。若传根域 `example.com` 会把 `cdn.example.com` 也收进来。

**修正（二选一，推荐 A）**：
- **A（更干净）**：在采集器 `_to_har_entry` 阶段就按精确域名过滤（Playwright `req.url` 自己 parse hostname），不依赖 importer 的 `filter_domain`，`options` 可留空；
- B：把 `domains[0]` 映射成 `options={'filter_domain': domains[0]}`，但接受子串误收风险。

### P2-4 去重必须显式 `import_mode='skip_existing'`（设计 §7.3 漏写）

`_exists()`（base.py:153）与去重**仅在 `import_mode == 'skip_existing'` 时生效**（base.py:174、251）。默认 `'add'` 模式会重复建 `ApiRequest`。

**影响**：与 Phase 1 已修的 P1-1 幂等目标直接冲突——pipeline 重入会重复生成接口用例。

**修正**：构造 importer 时显式 `import_mode='skip_existing'`（见 P1-1 正确写法）。这也是 Stage 4-6 幂等闭环的一环。

### P2-5 抓包含 WebSocket 时 `request_type` 会被强制为 HTTP（设计 §3.2/§11）

`ImportItem.to_api_request_data()`（base.py:48）**硬编码 `"request_type": "HTTP"`**。采集器若把 `resource_type='websocket'` 的请求也收进 HAR，落库后 `ApiRequest.request_type` 仍是 HTTP，类型失真。

**修正**：MVP 阶段 `resource_type` 只收 `xhr/fetch`（及 `document` 中疑似 API 的），**不收 websocket**；如确需 WS 用例，单独走 `api_testing` 的 WebSocket 建库路径，不在本 Phase 2 范围。§十一风险表应删除"websocket 捕获"表述。

---

## 三、P3 级（小遗漏）

### P3-1 取回 `api_collection_id` 的方式未落实（设计 §7.3）

`ImportResult`（base.py:70）**不返回 collection id**，只返回 `items`（每项含 `id/name/method/url`）。设计 §7.3 写 `run.artifacts['api_collection_id'] = collection.id`——但 `import_data` 没把 collection 对象返回。

**修正**：导入后 `ApiCollection.objects.filter(project=api_project, name=title).first()` 取回 id；或在 `import_data` 外包一层，先 `importer._get_or_create_collection()` 拿到 collection 再传 `import_data`。

### P3-2 设计 §一 表里把 `generate_test_cases_from_page_content` 列为"已具备"——应改为"不存在于 services，仅 models.py:906 有模型方法"

属文档准确性，已在 P1-2 修正。

---

## 四、修正后的核心伪代码（合并 P1-1/P1-3/P2-1~5/P3-1）

```python
# apps/pipeline/services.py —— run_phase1 末尾追加 Stage 4-6
if cfg.get('api_scan', {}).get('enabled'):
    api_cfg = cfg['api_scan']
    main_domain = (api_cfg.get('domains') or [urlparse(api_cfg['target_url']).hostname])[0]

    # Stage 4: 抓包（含登录）
    run.status = 'api_scanning'; run.current_stage = '接口扫描中'; run.progress = 80; run.save()
    from apps.ui_automation.traffic_capture import capture_traffic_sync
    traffic = capture_traffic_sync(                       # async 函数包一层同步
        api_cfg['target_url'], api_cfg.get('account',''), api_cfg.get('password',''),
        api_cfg.get('instruction',''), api_cfg)
    har = traffic['har']
    har.setdefault('log', {}).setdefault('pages', [{'title': f"接口扫描-{run.project.name}"}])  # P2-2

    # Stage 5: 落库（只调 import_data，collection 自动建；去重）
    run.status = 'api_importing'; run.current_stage = '接口入库中'; run.progress = 90; run.save()
    from apps.api_testing.importers import get_importer
    ImporterCls = get_importer('har')
    importer = ImporterCls(                            # P1-1：实例化 + 构造器传参
        project=run.project, collection=None, created_by=run.created_by,
        import_mode='skip_existing',                   # P2-4：去重幂等
        options={},                                    # P2-3：采集器已按域名过滤
    )
    result = importer.import_data(har)                # P2-1：只一步，无 preview
    api_ids = [it['id'] for it in result.items]
    collection = ApiCollection.objects.filter(project=run.project, name=f"接口扫描-{run.project.name}").first()  # P3-1

    # Stage 6: AI 分析补全（自写 prompt + requests.post，复用 AIServiceConfig）
    run.status = 'api_analyzing'; run.current_stage = '接口分析中'; run.progress = 95; run.save()
    from apps.api_testing.services import analyze_api_requests   # P1-3：自写，非现成函数
    analyze_api_requests(api_ids, api_cfg.get('instruction',''))

    run.artifacts.update({
        'api_request_count': traffic['request_count'],
        'login_detected': traffic['login_detected'],
        'api_collection_id': collection.id if collection else None,
        'api_analyzed_count': len(api_ids),
    })
```

---

## 五、结论

| 等级 | 项数 | 是否阻塞实现 |
|------|------|---------------|
| P1（签名/不存在/调不到） | 3 | **是**——照原伪代码实现会直接抛 TypeError 或 ImportError |
| P2（副作用/语义/去重） | 5 | 是——不修会建空集合、重复用例、域名误收、WS 类型失真 |
| P3（小遗漏） | 2 | 否——但建议一并改 |

**设计思路（浏览器驱动抓包、复用 HarImporter、AIServiceConfig 角色、PipelineRun 状态机扩展）方向完全正确，无需推翻。** 但伪代码中的 3 处承重调用（`import_data` 签名、`get_importer` 实例化、`generate_test_cases_from_page_content` 位置与归属）和 5 处语义点必须按本报告修正后，方可进入实现。

> 安全类（凭据明文、Environment.variables 未加密）按用户要求不阻塞，维持设计 §六/§十一 的记录。
