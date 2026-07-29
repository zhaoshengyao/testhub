# AI 测试全链路自动化流水线 — Phase 1 详细设计

> 范围：仅 Phase 1 = **需求分析 → 写用例(带结构化步骤) → 评审自动通过**
> 配套文档：`docs/AI流水线可行性分析.md`（总体方案与 4 缺口定义）
> 设计基准：代码实测（2026-07-22），字段/方法名均来自当前源码

---

## 1. 目标与范围

Phase 1 打通「需求 → 测试用例库 → 评审通过」最短闭环，攻克可行性分析中 **缺口 A（采纳不建 `TestCaseStep`）** 与 **缺口 B（评审无自动通过 API）**，并新建 `pipeline` 编排 app 把两步串起来。

**不在 Phase 1 范围**：UI 自动化（缺口 C）、接口自动化（缺口 D）、AI 配置三套统一（仅复用现有 `AIModelConfig`）。

**输入**：需求文本 / 需求文档 / 原型 URL + AI 指令 + 目标项目
**输出**：`testcases.TestCase`（含 `TestCaseStep`）+ `reviews.TestCaseReview`（状态 approved）

---

## 2. 新增 `pipeline` app 结构

```
apps/pipeline/
├── __init__.py
├── apps.py              # name='pipeline'
├── models.py            # PipelineRun
├── serializers.py       # PipelineRunSerializer / PipelineRunCreateSerializer
├── views.py             # PipelineRunViewSet (DRF)
├── tasks.py             # Celery 任务 run_pipeline_phase1
├── services.py          # 编排逻辑（生成/采纳/评审 的纯函数，便于测试）
├── urls.py              # router 注册
├── admin.py             # 注册 PipelineRun
└── migrations/
```

注册：在 `backend/settings.py` 的 `INSTALLED_APPS` 追加 `'apps.pipeline'`，在全局 `urls.py` 追加 `path('api/pipeline/', include('apps.pipeline.urls'))`。

---

## 3. PipelineRun 数据模型

`apps/pipeline/models.py`

| 字段 | 类型 | 说明 |
|------|------|------|
| `run_id` | CharField(50, unique) | 业务 ID，如 `PL-<uuid8>` |
| `name` | CharField(200) | 流水线名称 |
| `created_by` | FK(User) | 发起人（也是用例 author / 评审人） |
| `project` | FK(Project, null) | 目标项目；为空时回退首个可访问项目 |
| `phase` | CharField(default='phase1') | 阶段标识（预留 full） |
| `status` | CharField(choices) | 见下方状态机 |
| `current_stage` | CharField | 当前阶段文案，用于前端展示 |
| `progress` | IntegerField(default=0) | 0–100 |
| `input_config` | JSONField | 原始输入：`{source, requirement_text|document_id|target_url, ai_instruction, options}` |
| `artifacts` | JSONField(default=dict) | 产物引用：`{requirement_task_id, testcase_ids:[], review_id}` |
| `error_message` | TextField(blank) | 失败原因 |
| `created_at` / `updated_at` / `completed_at` | DateTimeField | 时间戳 |

**状态机**：`created → analyzing → writing_cases → reviewing → completed / failed / cancelled`

```python
STATUS_CHOICES = [
    ('created', '已创建'), ('analyzing', '需求分析中'),
    ('writing_cases', '写入用例中'), ('reviewing', '评审中'),
    ('completed', '已完成'), ('failed', '失败'), ('cancelled', '已取消'),
]
```

---

## 4. 缺口 A 改造：采纳时写入结构化 `TestCaseStep`

### 4.1 现有问题（已核实）
- `requirement_analysis/views.py:2365` 与 `:2228` 的 `TestCase.objects.create(...)` 仅写 `steps=test_case.get('steps','')` 扁平文本。
- 解析入口 `_parse_test_cases_content`（:2678）返回 dict 列表，每个 dict 的 `steps` 是**整段步骤文本**（如 `"1. 打开登录页\n2. 输入账号"`），未拆成单步。

### 4.2 新增步骤拆分辅助函数
放在 `requirement_analysis/case_parser.py`（新建独立工具模块，供采纳逻辑与 pipeline service 共同复用）：

```python
import re

# ⚠️ 修正（三次审核 2026-07-22）：原写法 def _split_steps_text(self, ...) 含无用 self 参数。
# 此函数不依赖任何实例状态，应为模块级独立函数。
def split_steps_text(steps_text):
    """将整段步骤文本拆成 [(action, expected), ...] 列表。
    支持 '1. xxx' / '步骤1：xxx' / '- xxx' / 纯换行 四种格式。"""
    if not steps_text:
        return []
    lines = [l.strip() for l in steps_text.split('\n') if l.strip()]
    steps, n = [], 0
    for line in lines:
        # 去序号前缀
        m = re.match(r'^(?:\d+[\.\、]?|步骤\s*\d+|[-•*])\s*[:：]?\s*(.*)$', line)
        action = m.group(1) if m else line
        # 若步骤内含 '预期/结果：' 则拆分
        em = re.search(r'(?:预期|结果|expect)[:：]\s*(.*)$', action)
        expected = em.group(1).strip() if em else ''
        if em:
            action = action[:em.start()].strip()
        if action:
            n += 1
            steps.append({'step_number': n, 'action': action, 'expected': expected})
    return steps
```

> ⚠️ **修正（三次审核 2026-07-22）**：`_parse_test_cases_content`（views.py:2678）和 `_map_priority`（views.py:2931）均为 ViewSet **实例方法**（`def method(self, ...)`），pipeline service 无法直接调用。需将这两个函数及其依赖（`_parse_table_format` / `_parse_text_format` / `_extract_field_value`）一并抽取到 `apps/requirement_analysis/case_parser.py` 作为模块级独立函数，然后 ViewSet 和 pipeline service 各自 import 调用。

### 4.3 推荐做法：testcases 新增「批量 + 嵌套步骤」端点（一次性解决缺口 A 与后续复用）
`apps/testcases/serializers.py` 新增可写嵌套序列化器：

```python
class TestCaseStepWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = TestCaseStep
        fields = ['step_number', 'action', 'expected']

class TestCaseWithStepsSerializer(serializers.ModelSerializer):
    step_details = TestCaseStepWriteSerializer(many=True, required=False)
    class Meta:
        model = TestCase
        # 注意：TestCase.author 是必填 FK（on_delete=CASCADE，无 null），必须纳入字段并在写入时提供
        fields = ['id', 'project', 'author', 'title', 'description', 'preconditions',
                  'expected_result', 'priority', 'test_type', 'status', 'step_details']
        # ⚠️ 修正（三次审核 2026-07-22）：TestCase.title / expected_result 均无 blank=True，
        # DRF ModelSerializer 会自动生成 allow_blank=False → AI 解析出的用例可能 expected 为空
        # （文本格式解析器仅在行含"预期"关键词时才设 expected key），空字符串会触发验证失败。
        extra_kwargs = {
            'expected_result': {'allow_blank': True, 'required': False},
            'title': {'allow_blank': True, 'required': False},
        }
    def create(self, validated):
        steps = validated.pop('step_details', [])
        tc = TestCase.objects.create(**validated)   # validated 必须含 author
        for s in steps:
            TestCaseStep.objects.create(testcase=tc, **s)
        return tc
```

> ⚠️ **修正（二次审核 2026-07-22）**：`apps/testcases/views.py` 用的是 `TestCaseListCreateView(generics.ListCreateAPIView)`（非 ViewSet），**`@action` 装饰器无法使用**（它要求 `ViewSetMixin`）。改为新增一个独立的 `CreateAPIView` 并单独注册 URL：

```python
# apps/testcases/views.py
class TestCaseBulkCreateView(generics.CreateAPIView):
    """批量创建用例（含嵌套步骤），事务保证原子性。"""
    serializer_class = TestCaseWithStepsSerializer
    permission_classes = [permissions.IsAuthenticated]

    def create(self, request, *args, **kwargs):
        from django.db import transaction
        items = request.data if isinstance(request.data, list) else request.data.get('cases', [])
        created = []
        with transaction.atomic():
            for item in items:
                ser = self.get_serializer(data=item)
                ser.is_valid(raise_exception=True)
                created.append(ser.save())
        return Response({'count': len(created), 'ids': [c.id for c in created]},
                        status=status.HTTP_201_CREATED)
```
```python
# apps/testcases/urls.py（或在全局 router 之外单独 path）
path('testcases/bulk-create/', TestCaseBulkCreateView.as_view(), name='testcase-bulk-create'),
```
> 路由：`POST /api/testcases/bulk-create/`

### 4.4 改造 `batch_adopt` / `save_to_records`
将两段 `TestCase.objects.create(...)` 替换为调用上面的批量逻辑：

```python
cases_payload = []
for tc in test_cases:
    steps = split_steps_text(tc.get('steps', ''))
    cases_payload.append({
        'project': project.id,
        'author': run.created_by.id,        # TestCase.author 必填，必须提供
        'title': tc.get('scenario', '测试用例'),
        'description': tc.get('scenario', ''),
        'preconditions': tc.get('precondition', ''),
        'expected_result': tc.get('expected', ''),
        'priority': map_priority(tc.get('priority', '中')),  # 输出: critical/high/medium/low
        'test_type': 'functional',
        'status': 'draft',
        'step_details': steps,
    })
# ⚠️ 修正（三次审核 2026-07-22）：
# pipeline service 内部建议直接用 ORM 创建（与现有 batch_adopt 一致），绕过 DRF 验证：
#   tc = TestCase.objects.create(project=..., author=..., title=..., ...)
#   for s in steps: TestCaseStep.objects.create(testcase=tc, **s)
# 外部 API 端点 TestCaseBulkCreateView 才走 TestCaseWithStepsSerializer（含 extra_kwargs 放宽验证）。
# 注意：split_steps_text / map_priority / parse_test_cases_content 均需从 case_parser.py 导入。
```

> 注：`_map_priority` 已存在（P0–P3 ↔ requirements 的 中/高），无需新写。

---

## 5. 缺口 B 改造：评审自动通过

### 5.1 新增 `auto_approve` action
`apps/reviews/views.py` 的 `TestCaseReviewViewSet`：

```python
@action(detail=True, methods=['post'])
def auto_approve(self, request, pk=None):
    """自动通过评审：以指定 reviewer（默认 request.user）身份直接 approved。"""
    review = self.get_object()
    reviewer = request.user
    reviewer_id = request.data.get('reviewer_id')
    if reviewer_id:
        from apps.users.models import User
        reviewer = User.objects.get(id=reviewer_id)
    assignment, _ = ReviewAssignment.objects.get_or_create(review=review, reviewer=reviewer)
    assignment.status = 'approved'
    assignment.comment = request.data.get('comment', 'AI 自动评审通过')
    assignment.checklist_results = request.data.get('checklist_results', {})
    assignment.reviewed_at = timezone.now()
    assignment.save()
    # 所有分配均通过则整体通过
    if not ReviewAssignment.objects.filter(review=review, status='pending').exists():
        review.status = 'approved'
        review.completed_at = timezone.now()
        review.save()
    return Response({'status': review.status, 'review_id': review.id})
```
> 路由：`POST /api/reviews/reviews/{id}/auto_approve/`

### 5.2 AI 评审人策略（Phase 1 简化）
- 流水线在服务端调用，**以 `PipelineRun.created_by` 作为 reviewer**（无需新建系统用户，规避权限复杂度）。
- 若未来要区分「AI 评审」与「人评审」，可建 `username='ai_reviewer'` 的系统用户并赋权限，流水线传 `reviewer_id` 即可，接口已预留。

---

## 6. 编排服务：Celery 任务链

> **基础设施已就绪，无需新建。** 项目已集成 Celery 5.3.4 + Redis（`backend/celery.py` 暴露 `celery_app`，`settings.py:321` 配置 `CELERY_BROKER_URL`/`CELERY_RESULT_BACKEND`，Worker 启动命令 `celery -A backend worker -l info` 已可用）。现有 `apps/api_testing/tasks.py`、`apps/app_automation/tasks.py` 均为 `@shared_task` 写法，Phase 1 直接沿用同一约定——只需新增 `apps/pipeline/tasks.py` 一个任务文件即可。

`apps/pipeline/tasks.py` + `services.py`

### 6.1 生成触发（复用现有 async 逻辑，已核实）

> ⚠️ **修正（二次审核 2026-07-22）**：`generate_test_cases_stream`（模型方法 `models.py:762`）内部直接解引用 `task.writer_prompt_config.content`（:776）与 `task.writer_model_config`（:811），二者 FK 默认 `null=True` 且创建任务时**不自动填充**（serializer `create` 仅设 `created_by`/`task_id`）。因此流水线**必须**在生成前解析并注入这两个配置，否则一进入生成即 `AttributeError` 崩溃。
>
> 解析入口（已核实存在）：
> - `AIModelConfig.get_active_config(model_type, role)` → `apps/requirement_analysis/models.py:251`（`model_type` ∈ deepseek/qwen/siliconflow/zhipu/other，`role` ∈ writer/reviewer/browser_use_text）
> - `PromptConfig.get_active_config(prompt_type)` → `:284`（`prompt_type` ∈ writer/reviewer）
>
> 因 `get_active_config` 需要 `model_type`，而 writer 可能有多类型配置，建议新增一个轻量解析：`AIModelConfig.objects.filter(role='writer', is_active=True).first()`（忽略类型，取首个激活的 writer 配置）。reviewer 同理。若取不到则抛出清晰错误「未配置编写模型/提示词，请先在需求分析模块配置」。

现有 `requirement_analysis/views.py:1309` 的 `execute_task` 用 `asyncio` 事件循环调 `task.generate_test_cases_stream(callback=None)`（模型方法本身是**实例方法**，第一参 `task` 即自身，调用形态 `task.generate_test_cases_stream(callback=None)` 正确）。但该方法**只返回文本，不落库 `final_test_cases`，也不置 `status='completed'`**（落库是外层 `execute_task` 在 :1401-1403 做的）。所以流水线的 `_run_generation` 必须**自行捕获返回值并持久化**：

```python
def _resolve_writer_configs():
    """解析激活的编写模型 + 提示词配置；取不到抛清晰错误。"""
    from apps.requirement_analysis.models import AIModelConfig, PromptConfig
    writer_model = AIModelConfig.objects.filter(role='writer', is_active=True).first()
    writer_prompt = PromptConfig.get_active_config('writer')
    if not writer_model or not writer_prompt:
        raise RuntimeError('未配置编写模型/提示词，请先在需求分析模块配置 active 的 writer 模型与提示词')
    return writer_model, writer_prompt

def _run_generation(task: TestCaseGenerationTask):
    """同步触发异步生成，阻塞直到完成，并负责持久化结果与状态。"""
    writer_model, writer_prompt = _resolve_writer_configs()
    task.writer_model_config = writer_model
    task.writer_prompt_config = writer_prompt
    task.save(update_fields=['writer_model_config', 'writer_prompt_config'])

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        # ⚠️ 修正（二次审核 2026-07-22）：必须按 task_type 分流。
        # ai_recognition 模式不走 generate_test_cases_stream（它只读 requirement_text），
        # 而是先 access_and_analyze_page 抓页面，再 generate_test_cases_from_page_content（models.py:906）。
        # 两种方法都依赖 writer_prompt_config/writer_model_config（已在上方注入）。
        if task.task_type == 'ai_recognition' and task.target_url:
            from apps.requirement_analysis.services import AIService
            analysis_result = loop.run_until_complete(
                AIService.access_and_analyze_page(task.target_url, task.ai_instruction)
            )
            page_content = analysis_result.get('page_content', '')
            if not page_content:
                raise RuntimeError(
                    f"页面访问失败: {analysis_result.get('analysis_summary', '未知错误')}"
                )
            full_content = loop.run_until_complete(
                task.generate_test_cases_from_page_content(
                    page_content, task.ai_instruction, callback=None
                )
            )
        else:
            # 文本需求模式
            full_content = loop.run_until_complete(
                task.generate_test_cases_stream(callback=None)
            )
    finally:
        loop.close()

    # 持久化（模型方法不做这步，必须手动补）
    task.final_test_cases = full_content
    task.generated_test_cases = full_content
    task.status = 'completed'
    task.progress = 100
    task.completed_at = timezone.now()
    task.save()
```

### 6.2 主任务 `run_pipeline_phase1`

```python
@shared_task(bind=True, max_retries=2)
def run_pipeline_phase1(self, pipeline_run_id):
    from .services import run_phase1
    try:
        run_phase1(pipeline_run_id)
    except Exception as exc:
        run = PipelineRun.objects.get(id=pipeline_run_id)
        run.status = 'failed'
        run.error_message = str(exc)[:2000]
        run.save()
        raise
```

`apps/pipeline/services.py`（纯函数，便于单测）：

```python
def run_phase1(pipeline_run_id):
    run = PipelineRun.objects.get(id=pipeline_run_id)
    cfg = run.input_config

    # Stage 1: 需求分析
    run.status = 'analyzing'; run.current_stage = '需求分析中'; run.save()
    task = TestCaseGenerationTask.objects.create(
        task_id=f"PL-{uuid.uuid4().hex[:12]}",   # 用 12 位降低唯一约束碰撞概率（原 8 位过于冒险）
        title=run.name,
        task_type=cfg['source'],                 # 'text' | 'ai_recognition'
        requirement_text=cfg.get('requirement_text', ''),
        target_url=cfg.get('target_url', ''),
        ai_instruction=cfg.get('ai_instruction', ''),
        project=run.project,
        created_by=run.created_by,
        # writer_model_config / writer_prompt_config 留给 _run_generation 解析注入
    )
    _run_generation(task)   # 内部已解析配置 + 持久化 final_test_cases + 置 completed
    if not task.final_test_cases:
        raise RuntimeError(task.error_message or '需求生成未完成（final_test_cases 为空）')
    run.artifacts['requirement_task_id'] = task.task_id
    run.progress = 35

    # Stage 2: 写用例（带步骤）
    run.status = 'writing_cases'; run.current_stage = '写入用例中'; run.save()
    testcase_ids = _adopt_to_testcases_with_steps(task, run.project, run.created_by)
    run.artifacts['testcase_ids'] = testcase_ids
    run.progress = 75

    # Stage 3: 评审自动通过
    run.status = 'reviewing'; run.current_stage = '评审中'; run.save()
    review = _auto_review(testcase_ids, run)
    run.artifacts['review_id'] = review.id

    # 完成
    run.status = 'completed'; run.progress = 100
    run.completed_at = timezone.now(); run.save()
```

`_adopt_to_testcases_with_steps`：复用第 4 节的解析+批量逻辑，返回 `[id,...]`。
`_auto_review`：创建 `TestCaseReview`（title、creator），再通过 `.add()` 设置 M2M 关联（`review.projects.add(project)`、`review.testcases.add(*testcase_ids)`——**M2M 字段不能在 `objects.create()` 中传入**），再调 `auto_approve` 逻辑将以 `created_by` 通过。

---

## 7. API 设计

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/pipeline/runs/` | 创建并启动 Phase 1 流水线 |
| GET | `/api/pipeline/runs/` | 列表 |
| GET | `/api/pipeline/runs/{id}/` | 详情（含 artifacts / status / progress） |
| POST | `/api/testcases/bulk-create/` | **新增**：批量+嵌套步骤建用例 |
| POST | `/api/reviews/reviews/{id}/auto_approve/` | **新增**：自动通过评审 |

**创建流水线请求示例**：
```json
{
  "name": "登录模块自动化用例生成",
  "project_id": 1,
  "input_config": {
    "source": "text",
    "requirement_text": "用户可通过账号密码登录，支持记住我...",
    "ai_instruction": "生成正向+异常用例",
    "options": {"auto_review": true}
  }
}
```
响应：`{"id": 12, "run_id": "PL-ab12cd34", "status": "analyzing"}` —— 前端轮询详情即可看进度。

---

## 8. 前端（Phase 1 最小化）
- Phase 1 不强制改前端：可用 API + 现有「用例库 / 评审」页面查看产物。
- 建议最小增量：在 `assistant` 模块或「需求分析」页加一个「一键生成并评审」按钮，调用 `POST /api/pipeline/runs/`，弹窗轮询 `progress`。
- 完整流水线看板留到 Phase 4。

---

## 9. 测试策略（补测，维持全绿基线）
- `apps/pipeline/tests.py`：
  - `PipelineRunModelTests`：创建 / 状态流转 / artifacts 更新
  - `Phase1ServiceTests`：mock `_resolve_writer_configs` + `_run_generation`（不真打 AI），验证 生成→建用例(含步骤)→建评审(approved) 全链路
  - `RunGenerationDispatchTests`：验证 `_run_generation` 按 task_type 分流——text 走 `generate_test_cases_stream`；ai_recognition 走 `access_and_analyze_page` + `generate_test_cases_from_page_content`；writer 配置缺失抛清晰错误
  - `RunPipelinePhase1TaskTests`：Celery task 成功 / 失败重试
- `apps/testcases/tests.py`：新增 `TestCaseBulkCreateView` 端点测试（含嵌套步骤落库、`author` 必填校验、事务回滚）
- `apps/reviews/tests.py`：新增 `auto_approve` action 测试（单评审人直接 approved；多评审人需全通过）
- `apps/requirement_analysis/tests.py`：新增 `case_parser` 独立函数单测（`split_steps_text` 多格式 + `parse_test_cases_content` 表格/文本 + `map_priority` 全映射）+ `batch_adopt` 现写 `TestCaseStep` 的断言；覆盖 `expected_result` 空值场景

---

## 10. 实施步骤清单（可勾选执行）

- [ ] 1. 创建 `apps/pipeline` app（结构见 §2），注册 INSTALLED_APPS + urls
- [ ] 2. 写 `PipelineRun` 模型 + migration
- [ ] 3. 新建 `apps/requirement_analysis/case_parser.py`：将 `_parse_test_cases_content` / `_parse_table_format` / `_parse_text_format` / `_extract_field_value` / `_map_priority` 从 ViewSet 实例方法抽取为模块级独立函数；新增 `split_steps_text`（无 `self`）
- [ ] 4. testcases 新增 `TestCaseStepWriteSerializer` + `TestCaseWithStepsSerializer`（**含 `author` 字段 + `extra_kwargs` 放宽 `expected_result`/`title` 的 `allow_blank`**）+ 独立 `TestCaseBulkCreateView(CreateAPIView)` + URL（**非 `@action`**）
- [ ] 5. 改造 `batch_adopt` / `save_to_records` 改用 `case_parser` 独立函数 + 批量逻辑（含步骤，payload 带 `author`）；pipeline service 内部用 ORM 直接创建
- [ ] 6. reviews 新增 `auto_approve` action（TestCaseReviewViewSet 是 ModelViewSet，`@action` 可用 ✅）
- [ ] 7. 写 `pipeline/services.py`（run_phase1 / **_resolve_writer_configs** / _run_generation[持久化+注入配置+task_type分流] / _adopt[ORM直接创建+调case_parser] / _auto_review[create+M2M.add+auto_approve]）
- [ ] 8. 写 `pipeline/tasks.py`（新增 `run_pipeline_phase1` `@shared_task`，沿用现有 Celery+Redis 基础设施，无需搭建）
- [ ] 9. 写 `PipelineRunViewSet` + serializers + urls + admin
- [ ] 10. 补全套测试（见 §9，重点 mock `_resolve_writer_configs` 与 `_run_generation`；覆盖 `case_parser` 独立函数单测 + `expected_result` 空值场景）
- [ ] 11. 跑全量测试确认 527+ 全绿；前端构建确认无错

---

## 11. 风险与兜底（非安全类）
- **前置依赖（新增）**：流水线运行前必须存在「激活的 writer 模型配置 + writer 提示词配置」（需求分析模块）。缺失时 `_resolve_writer_configs` 抛清晰错误，任务置 `failed`，不污染用例库。
- **ai_recognition 模式额外依赖**：原型 URL 模式调用 `AIService.access_and_analyze_page`（services.py:120），内部启动 browser-use 浏览器代理（`run_full_process_sync`）。需确保 browser-use + AI agent 已配置且运行环境支持浏览器启动；否则应降级为 `text` 模式（手动粘贴需求文本）。
- **AI 生成质量**：Phase 1 评审为「自动通过」，但产物留在用例库供人工抽检；建议 `options.auto_review=false` 时停在 reviewing 等人工。
- **生成失败/超时**：Celery task `max_retries=2`；`PipelineRun` 记 `error_message`，不污染用例库（写用例在生成成功之后）。
- **项目回退**：`project` 为空时复用现有「首个可访问项目 / 默认项目」逻辑（已在 `batch_adopt` 中验证）。
- **步骤拆分准确率**：`_split_steps_text` 对编号/步骤N/无序列表兼容；复杂多段步骤建议评分后人工微调（不影响主链路）。
- **评审自动通过近似**：`auto_approve` 按「无 pending 即整体 approved」判定；若某分配为 rejected 亦会判通过（Phase 1 单评审人场景无此问题，后续可收紧为「全 approved 才通过」）。

---

## 12. 下一步
确认本设计后，可按 §10 清单直接实现 Phase 1（预计改动 ~7 个文件，新增 1 个 app，约 +400 行）。
后续 Phase 2/3/4 设计将在 Phase 1 验收后再展开。

---

## 13. 二次审核记录（2026-07-22，对照源码逐条核实）

对设计文档做了代码级复核，发现 **6 处需修正点（含 2 个致命缺陷 + 1 个中高危）**，已全部就地修正：

| # | 严重度 | 原文档问题 | 核实证据 | 修正 |
|---|--------|-----------|----------|------|
| 1 | 🔴 致命 | `TestCaseWithStepsSerializer` 字段缺 `author`，`create()` 用 `TestCase.objects.create(**validated)` | `testcases/models.py:42` `author` 为必填 FK（CASCADE，无 null） | 字段加入 `author`；payload 传 `author=run.created_by.id` |
| 2 | 🔴 致命 | `run_phase1` 建 `TestCaseGenerationTask` 未注入 `writer_model_config`/`writer_prompt_config` | `models.py:776` 解引用 `.content`、`:811` 用 `writer_model_config`，二者默认 null 且不自动填充 | `_resolve_writer_configs()` 用 `AIModelConfig.objects.filter(role='writer',is_active=True).first()` + `PromptConfig.get_active_config('writer')` 注入；缺失抛清晰错误 |
| 3 | 🟠 中 | `bulk-create` 写成 `@action` 挂在 `TestCaseListCreateView` | `testcases/views.py:20` 是 `generics.ListCreateAPIView`，**非 ViewSet**，`@action` 不可用 | 改为独立 `TestCaseBulkCreateView(CreateAPIView)` + 单独 URL |
| 4 | 🟠 中 | `_run_generation` 仅 `loop.run_until_complete(task.generate_test_cases_stream(...))` | 模型方法只 `return full_content`（:840），**不落库 `final_test_cases`、不置 `status='completed'`**（落库由外层 `execute_task` :1401-1403 完成） | 捕获返回值，手动写 `final_test_cases`/`generated_test_cases`/`status='completed'`/`progress=100` 并 save |
| 5 | 🟡 低 | `task_id=f"PL-{uuid.uuid4().hex[:8]}"` 唯一约束碰撞风险 | `models.py:360` `task_id` 有 `unique=True`；8 位 hex 长运行有碰撞概率 | 改为 `[:12]`；建议后续改 full uuid |
| 6 | 🟠 中高 | `_run_generation` 对所有 task_type 都调 `generate_test_cases_stream`，但 ai_recognition 模式不走它 | `views.py:1370-1390`：ai_recognition 先 `AIService.access_and_analyze_page`（services.py:120）抓页面，再 `generate_test_cases_from_page_content`（models.py:906）；`generate_test_cases_stream` 只读 `requirement_text`，原型 URL 场景会产出空内容 | `_run_generation` 按 `task_type` 分流：ai_recognition → 抓页+`generate_test_cases_from_page_content`；text → `generate_test_cases_stream`。两方法均依赖 writer 配置（已在 #2 注入） |

**已确认正确的部分（无需改）**：
- Celery 5.3.4 + Redis 已集成（`backend/celery.py` + `settings.py:321`），`run_pipeline_phase1` 仅需新增 `@shared_task` 文件。
- `reviews.TestCaseReviewViewSet(viewsets.ModelViewSet)`（`views.py:17`），`auto_approve` 的 `@action` 合法；路由前缀 `api/reviews/` + `reviews`（urls.py:6）→ `/api/reviews/reviews/{id}/auto_approve/` 路径正确。
- `ReviewAssignment` 字段/`status` 取值、`unique_together=['review','reviewer']` 与 `auto_approve` 逻辑吻合。
- `_map_priority`（`views.py:2931`）真实存在，映射 中→medium/高→high/…（输出为 critical/high/medium/low，非 P0-P3，文档措辞已修正）。
- 缺口 A/B 的根本判断（采纳只写 `steps` 扁平文本、评审无自动通过 API）经 `batch_adopt:2365` 与 `reviews/views.py` 全文核实，属实。
- 全局 `backend/urls.py` 注册风格 `path('api/<app>/', include(...))` 与文档 `path('api/pipeline/', include('apps.pipeline.urls'))` 一致。

---

## 14. 三次审核记录（2026-07-22，对照源码逐条核实）

在二次审核基础上，对前两轮未深查的细节做了第三轮代码级复核，发现 **6 处需修正点（2 中 + 4 低）**，已全部就地修正：

| # | 严重度 | 原文档问题 | 核实证据 | 修正 |
|---|--------|-----------|----------|------|
| 7 | 🟠 中 | `TestCaseWithStepsSerializer` 未处理 `expected_result`/`title` 的 `allow_blank=False` | `testcases/models.py:37` `expected_result = models.TextField(verbose_name='预期结果')` 无 `blank=True`；`:33` `title` 同样无 `blank=True`。DRF ModelSerializer 自动生成 `allow_blank=False` → AI 解析的用例 `expected` 可能为空（文本格式解析器仅在行含"预期"关键词时才设该 key），传空字符串会触发 "This field may not be blank." 验证失败 | `TestCaseWithStepsSerializer.Meta.extra_kwargs` 加入 `expected_result: {allow_blank: True, required: False}` + `title: {allow_blank: True, required: False}` |
| 8 | 🟠 中 | `_parse_test_cases_content` 与 `_map_priority` 是 ViewSet **实例方法**，pipeline service 无法调用 | `views.py:2678` `def _parse_test_cases_content(self, content):` — 调用处 `:2311` `self._parse_test_cases_content(task.final_test_cases)`；`:2931` `def _map_priority(self, ...)` — 调用处 `:2373` `self._map_priority(...)`。pipeline service 无 `self` 上下文 | 新建 `apps/requirement_analysis/case_parser.py`，将 `_parse_test_cases_content` / `_parse_table_format` / `_parse_text_format` / `_extract_field_value` / `_map_priority` 抽取为模块级独立函数；ViewSet 和 pipeline service 各自 import |
| 9 | 🟡 低 | `split_steps_text` 含无用 `self` 参数 | §4.2 原写法 `def _split_steps_text(self, steps_text):` — 函数体不引用 `self`；作为独立函数调用时 `self` 会导致 TypeError | 去掉 `self`，改为 `def split_steps_text(steps_text):`；放置于 `case_parser.py` |
| 10 | 🟡 低 | `_auto_review` 描述 M2M 字段可在 `create()` 中传入 | `reviews/models.py:27,28` — `projects`/`testcases` 均为 `ManyToManyField`，不能在 `objects.create()` 中设值 | 明确：先 `TestCaseReview.objects.create(title=..., creator=...)`，再 `review.projects.add(project)` + `review.testcases.add(*testcase_ids)` |
| 11 | 🟡 低 | `ai_recognition` 模式依赖 browser-use 未标注 | `services.py:141` — `access_and_analyze_page` 内部调 `run_full_process_sync`（来自 `apps.ui_automation.ai_agent`），启动浏览器代理 | §11 风险章节新增「ai_recognition 模式额外依赖」条目：需 browser-use + AI agent 已配置且环境支持浏览器启动 |
| 12 | 🟡 低 | §4.4 占位代码 `resp = TestCaseWithStepsSerializer` 仅引用类未实例化 | §4.4 原文 — 不构成可执行逻辑 | 明确：pipeline service 内部用 ORM 直接创建（与现有 `batch_adopt` 一致），外部 API 端点才走序列化器 |

**已确认正确的部分（无需改）**：
- `TestCaseStep` 字段（`testcase` FK / `step_number` / `action` / `expected`）与文档 `TestCaseStepWriteSerializer` 完全吻合（`testcases/models.py:56-61`）。
- `_parse_test_cases_content` 表格格式（`:2697`）与文本格式（`:2760`）输出 key 一致：`scenario` / `precondition` / `steps` / `expected` / `priority`（文本格式可能缺部分 key，用 `.get(key, '')` 兜底）。
- `access_and_analyze_page` 返回结构 `{url, instruction, page_content, analysis_summary}` 与文档 `_run_generation` 的 `.get('page_content', '')` / `.get('analysis_summary', ...)` 吻合（`services.py:175-180`）。
- `generate_test_cases_from_page_content` 签名 `(task, page_content, instruction, callback=None) -> str` 与文档调用 `task.generate_test_cases_from_page_content(page_content, task.ai_instruction, callback=None)` 吻合（`models.py:906-911`）。
- `TestCaseGenerationTask` 字段（`task_id` unique / `task_type` choices / `project` FK null / `created_by` FK required / `final_test_cases` + `generated_test_cases` TextField / `status` choices 含 'completed'）与文档 `run_phase1` 创建逻辑完全吻合（`models.py:338-432`）。
- `TestCaseReview` 字段（`title` required / `creator` FK CASCADE required / `projects` M2M / `testcases` M2M / `status` default='pending' / `completed_at` null）与文档 `_auto_review` 逻辑吻合（`reviews/models.py:8-37`）。
- `ReviewAssignment.checklist_results` 为 `JSONField(default=dict)`，文档 `auto_approve` 中 `assignment.checklist_results = request.data.get('checklist_results', {})` 类型吻合（`reviews/models.py:59`）。
