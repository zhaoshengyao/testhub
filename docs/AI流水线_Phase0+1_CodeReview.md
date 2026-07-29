# AI 测试流水线 Phase 0+1 代码审查报告

> 审查对象：Phase 0（pipeline 编排 app）+ Phase 1（需求 → 用例 → 评审）的全部后端 + 前端改动
> 审查日期：2026-07-24
> 基线：后端 555 tests 全绿、前端 `npm run build` 通过

## 一、审查范围

| 层 | 文件 |
|----|------|
| 后端 | `apps/pipeline/{models,serializers,views,tasks,services}.py` |
| 后端 | `apps/requirement_analysis/case_parser.py` + `views.py` |
| 后端 | `apps/testcases/serializers.py` + `views.py` + `urls.py` |
| 后端 | `apps/reviews/views.py`（`auto_approve` action） |
| 后端 | `backend/settings.py` + `backend/urls.py` |
| 前端 | `src/api/pipeline.js`、`src/views/pipeline/{PipelineList,PipelineDetail}.vue` |
| 前端 | `router/index.js`、`layout/index.vue`、`views/Home.vue`、i18n 三处 |

## 二、总体结论

核心链路（需求分析 → 写用例带步骤 → 自动评审）功能正确，测试覆盖到位。
存在 **1 个 P1 运行时数据一致性问题**（Celery 重试非幂等）需在进入 Phase 2 前修复；
其余为健壮性 / UX / 风格类建议。安全越权类问题按用户要求不处理。

---

## 三、P1 — 必须修复

### P1-1 Celery 重试非幂等，会重复写入数据

**位置**
- `apps/pipeline/tasks.py:9,29` — `@shared_task(bind=True, max_retries=2)` + `raise self.retry(...)`
- `apps/pipeline/services.py:191` — `run_phase1` 每次执行都从头 `TestCaseGenerationTask.objects.create(...)` → `_adopt_to_testcases_with_steps`（写 TestCase）→ `_auto_review`（写 Review）

**问题**
`run_phase1` 不是幂等的。一旦某个 Stage 抛异常（writer 配置缺失、AI 超时、解析 0 条用例等），`tasks.py` 会 `self.retry(countdown=60)` 最多 2 次，每次重试都**重新创建** `TestCaseGenerationTask` 并**重新写入一套 TestCase / Review**。最终状态虽标记为 `failed`，但数据库已留下重复用例与孤儿任务。

更糟的是：配置缺失类错误重试必然再次失败，`max_retries=2` 没有实际意义，只是放大脏数据。

**修复建议（任选其一，推荐 A+B）**

A. 去掉盲目重试，仅在真正瞬态错误时重试（或干脆 `max_retries=0`）：
```python
# tasks.py
@shared_task(bind=True, max_retries=0, name='apps.pipeline.run_pipeline_phase1')
```

B. `run_phase1` 入口加幂等保护 + 按 artifacts 复用已建对象：
```python
def run_phase1(pipeline_run_id):
    run = PipelineRun.objects.get(id=pipeline_run_id)
    if run.status == 'completed':
        return run                      # 已完成直接返回
    if run.status == 'failed' and run.artifacts.get('testcase_ids'):
        # 已有产物，说明之前部分成功过，避免重复写
        logger.warning(f'Pipeline {run.id} 已存在产物，跳过重复执行')
        return run
    ...
    # 重建 task 前先按 run 关联查找，而非无脑 create
    task = (TestCaseGenerationTask.objects
            .filter(project=run.project, title=run.name,
                    created_by=run.created_by)
            .order_by('-created_at').first())
    if task is None:
        task = TestCaseGenerationTask.objects.create(...)
```

C. 每个 Stage 用 `transaction.atomic()` 包裹，失败整体回滚（可消除孤儿，但重试仍会再建 task，需配合 A/B）。

---

## 四、P2 — 建议修复（健壮性 / UX）

### P2-1 列表页不轮询进度
`PipelineList.vue` 创建后仅 `loadRuns()` 刷新一次；运行中任务需用户手动刷新才能看到进度变化。`PipelineDetail.vue` 已有 5s 轮询，列表页建议对齐：当存在 `created/analyzing/writing_cases/reviewing` 状态的行时启用条件轮询。

### P2-2 `access_and_analyze_page` 无超时
`services.py:67` 在 Celery worker 内同步 `run_until_complete(access_and_analyze_page(...))` 访问外部 URL，无超时控制，可能长时间阻塞 worker 线程。建议加 `asyncio.wait_for(..., timeout=120)` 或传入 timeout 参数。

### P2-3 `parse_text_format` 误判用例起始
`case_parser.py:108` 用 `'测试用例' in line` 判定新用例开始。若正文出现「本测试用例验证登录」这类描述，会被误判为新用例，导致用例被错误切分。建议加强启发式：要求「用例」后紧跟编号 / 冒号 / 括号（如 `用例1`、`测试用例：`、`用例 N：`）。

### P2-4 `split_steps_text` 行内「→」误拆
`case_parser.py:251` 的行内预期正则 `^(.+?)\s*[→➡]\s*(.+)$` 会错误拆分 action 本身含「→」的步骤（如「点击 菜单→子菜单」）。建议仅当「→」位于行尾，或其后为「预期 / 结果」类关键词时才视为「动作→预期」拆分。

### P2-5 reviewing 阶段进度不推进
`services.py` 中 Stage 1(10) → Stage 2 完成(75) → Stage 3 reviewing 未更新 `progress`，前端进度条在评审阶段仍停在 75%。建议 Stage 3 进入时 `run.progress = 90`。

### P2-6 失败遗留孤儿对象
即使不重试，单次 `run_phase1` 在 Stage 2 中途失败也会留下已建的 `TestCaseGenerationTask` 与部分 `TestCase`。建议在 except 中按 `run.artifacts` 清理本次新建对象，或整体 `transaction.atomic()` 包裹 Stage 1–3。

---

## 五、P3 — 代码风格 / 小优化

| # | 位置 | 说明 |
|---|------|------|
| P3-1 | `PipelineDetail.vue:210` | `import { watch } from 'vue'` 写在 script 中部，应提到顶部 import 块 |
| P3-2 | `views.py:34-35` | `create` 里 `Project.objects.get(id=project)` 与 `validate_project_id` 重复查询，可复用 |
| P3-3 | `services.py:30` | `AIModelConfig.objects.filter(role='writer', is_active=True).first()` 多激活配置时不保证确定性，建议加 `order_by('id')` 或明确要求唯一 |

---

## 六、安全类（按用户要求不处理）

> 用户明确：「安全问题你不用操心，这个是操作人的风险」。以下仅作记录，不阻塞。

- **S-1** `TestCaseBulkCreateView`（`testcases/views.py:140`）未校验 `item['project']` 是否属于当前用户，任意认证用户可向任意 project 写入用例。
- **S-2** `auto_approve` action（`reviews/views.py:121`）的 `get_queryset` 未过滤 `creator`，任意认证用户可 auto-approve 任意 review。

（pipeline 内部调用均走 ORM 直写并受 `created_by` 过滤，不受 S-1/S-2 影响。）

---

## 七、验证状态

- 后端：`555 tests, 0 errors, 0 failures` ✅
- 前端：`npm run build` 成功（EXIT_CODE=0）✅
- 上述 P1/P2 问题均不影响现有单测通过，属运行时 / 边界场景加固。

## 八、建议修复优先级

1. **P1-1**（重试幂等）— 进入 Phase 2 前必须修
2. P2-5（progress 推进）+ P2-6（孤儿清理）— 与 P1-1 同源，一并处理
3. P2-1（列表轮询）/ P2-2（URL 超时）— 上线前修
4. P2-3 / P2-4（解析鲁棒性）— 随 Phase 2 解析增强一起改
5. P3-1~3 — 顺手改

---

## 九、修复记录（2026-07-24）

用户确认「P1+P2+P3 全修」，已全部落实并验证：**后端 555 tests OK、前端 `npm run build` OK**。

| 项 | 文件 | 修复方式 |
|----|------|----------|
| P1-1 | `pipeline/services.py` `tasks.py` | `run_phase1` 入口幂等（completed / failed+已有产物直接返回）；新增 `_get_or_create_generation_task` 复用已有 task 而非盲目 `create`；`tasks.py` 改 `max_retries=0` 关掉盲目重试 |
| P2-2 | `pipeline/services.py` | `_run_generation` 的 `access_and_analyze_page` 加 `asyncio.wait_for(timeout=120)`，防外部 URL 卡死 worker |
| P2-3 | `requirement_analysis/case_parser.py` | `parse_text_format` 的 `is_case_start` 改为要求「用例/测试用例/Test Case」在**行首**，避免「本测试用例验证…」被误判 |
| P2-4 | `requirement_analysis/case_parser.py` | `split_steps_text` 行内「→」仅当后接预期关键词（显示/返回/出现…）才拆分，且关键词纳入 `expected`（修正了初版正则吞噬「显示」二字的 bug，测试期望 `expected='显示登录表单'`） |
| P2-5 | `pipeline/services.py` | reviewing 阶段 `run.progress = 90`（原停 75） |
| P2-6 | `pipeline/services.py` | Stage 2（采纳用例）/ Stage 3（评审）各自包 `transaction.atomic()`，部分失败回滚该阶段、不留孤儿 |
| P2-1 | `frontend/views/pipeline/PipelineList.vue` | 列表页加条件轮询：存在运行态任务时每 5s 刷新，全部终态后自动停止 |
| P3-1 | `frontend/views/pipeline/PipelineDetail.vue` | `import { watch } from 'vue'` 从 script 中部移到顶部 import 块 |
| P3-2 | `pipeline/serializers.py` `views.py` | `PipelineRunCreateSerializer` 加 `create`（含单次 `Project.objects.get`），视图 `create` 改用 `serializer.save()`，去掉重复的 `Project` 查询 |
| P3-3 | `pipeline/services.py` | writer 配置查询加 `.order_by('id').first()` 保证确定性 |

安全类（S-1 bulk-create 越权 / S-2 auto_approve 越权）：**按用户要求未处理**。

---

## 十、二次复审记录（2026-07-24）

对第九章的修复做逐项复核（重新通读 `services.py / tasks.py / serializers.py / views.py / case_parser.py` 及前端两个页面），结果如下：

| 项 | 文件:行 | 复核结果 |
|----|----------|----------|
| P1-1 幂等 | `tasks.py:9` `services.py:241-246,260,275,293` | ✅ `max_retries=0`（关盲目重试）；入口 `completed` 直接返回、`failed`+已有产物跳过；`_get_or_create_generation_task` 复用同项目+标题+创建人的 task；Stage2/3 按 `artifacts` 跳过重做。**重复执行不再重复写用例/评审** |
| P2-1 列表轮询 | `PipelineList.vue:292-320` | ✅ `startListPolling` 存在运行态任务时每 5s 刷 `loadRuns()`，全部终态后 `stopListPolling`；`onMounted` 启动 |
| P2-2 URL 超时 | `services.py:68-75` | ✅ `asyncio.wait_for(access_and_analyze_page(...), timeout=120)` 包裹，防 worker 卡死 |
| P2-3 用例起始 | `case_parser.py:109-114` | ✅ `is_case_start` 用 `re.match(r'^(?:测试用例\|用例\|Test Case)', line)` 要求行首；「本测试用例验证…」不再误判 |
| P2-4 行内→ | `case_parser.py:253-258` | ✅ 行内「→」仅当后接预期关键词（显示/返回/出现/提示/预期/期望/结果）才拆分，且关键词纳入 `expected`；「点击 菜单→子菜单」不误拆；`expected='显示登录表单'` 正确 |
| P2-5 reviewing 进度 | `services.py:290` | ✅ reviewing 进入时 `run.progress = 90`（原卡 75） |
| P2-6 孤儿清理 | `services.py:277,294` | ✅ Stage2（`_adopt_to_testcases_with_steps`）、Stage3（`_auto_review`）各自包 `transaction.atomic()`，部分失败回滚该阶段、不留孤儿 |
| P3-1 watch import | `PipelineDetail.vue:123` | ✅ `watch` 已并入顶部 `import { ref, computed, onMounted, onUnmounted, watch } from 'vue'`，中部无重复 import |
| P3-2 去重查询 | `serializers.py:73-92` `views.py:34` | ✅ `PipelineRunCreateSerializer.create` 内单次 `Project.objects.get`；视图 `create` 改用 `serializer.save()`，无重复查库 |
| P3-3 确定性 | `services.py:33` | ✅ writer 配置查询加 `.order_by('id').first()` |

### 复审新增发现（非本次引入，不阻塞）

- **F-1（轻微 / 前端）** `PipelineList.vue:189` 的 `statusMap` 与 `PipelineDetail.vue:137` 的 `statusMap` 在 `setup` 时一次性求值（`const`），非 `computed`。运行时切换中/英语言，状态标签不会自动刷新（需重进页面）。属初始实现既有行为，非本次修复引入，建议后续统一改为 `computed` 或 `t()` 内联。
- **F-2（已验证安全，仅记录）** `run_phase1` 在 `_resolve_writer_configs` 前置检查失败（writer 配置缺失）时会抛 `RuntimeError`，此时 `run.status` 仍为 `created`，由 `tasks.py` 捕获后置 `failed`+`error_message`。下次重入因无 `testcase_ids` 会重新执行并再次失败——属预期（配置类错误本就需人工修复配置），不放大脏数据。

### 复审结论

P1/P2/P3 全部 9 项修复**正确落地、逻辑闭环**；未引入新的功能性 bug。后端 555 tests 全绿、前端 `npm run build` 通过的状态维持有效（本次复审未改动代码）。安全类 S-1/S-2 按用户要求不处理。Phase 0+1 质量闸门通过，可进入 Phase 2。
