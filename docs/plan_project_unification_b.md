# 方案 B 详细实施计划：项目(Project)统一到主 `projects.Project`

> 目标：删除分散在 `api_testing / ui_automation / app_automation / mock_server` 的 4 张独立项目表，
> 让所有测试类型的业务数据直接 `ForeignKey('projects.Project')`，以主项目表为唯一项目源。
> 文档状态：**v4（在 v3 基础上，按复审报告 v3 的 N1–N7 修正：消除分批空窗、补全各批 data 草图、空值兜底、信号提醒）**，尚未执行任何迁移/代码改动。

---

## 0. 背景与现状（调研结论摘要）

平台当前存在 **5 张互不关联的项目表**，无 signal、无定时同步：

| 表 | 模型 | db_table | 被引用业务模型数 | 独有字段 | 难度 |
|---|---|---|---|---|---|
| 主项目 | `projects.Project` | `projects` | 11 模型 / 14 处（核心表） | 无 | — |
| 接口项目 | `api_testing.ApiProject` | `api_projects` | 3（ApiCollection/Environment/TestSuite） | `project_type`、`start_date`、`end_date` | 中 |
| UI 项目 | `ui_automation.UiProject` | `ui_projects` | 12 | `base_url`、`start_date`、`end_date` | 高 |
| APP 项目 | `app_automation.AppProject` | `app_projects` | 4 | `start_date`、`end_date` | 低 |
| Mock 项目 | `mock_server.MockProject` | `mock_projects` | 2（MockRoute/MockLog） | `project_key`(URL契约)、`cors_enabled`、`is_public`、`base_url` | 最高 |

**核心矛盾**：同一业务项目需在 5 处分别建立、数据割裂；pipeline 已直接读主表，与 4 业务表形成"双轨"。

**迁移难度排序（已确认）**：`AppProject` < `ApiProject` < `UiProject` < `MockProject`（独占 `project_key` 被 `/mock/<key>/` 路由硬消费，最后做）。

---

## 1. 目标数据模型设计

### 1.1 主 `Project` 扩展字段（吸收业务项目独有配置，单一表承载）

在 `apps/projects/models.py` 的 `Project` 上新增**全部可空**字段，避免破坏既有 11 处引用：

```python
import uuid
from django.db import models

# 项目分类（前端导航/筛选维度；原有主项目标记为 core）
CATEGORY_CHOICES = [
    ('core', '通用'),     # 用例/缺陷/报告/AI 等原有主项目
    ('api', '接口测试'),
    ('ui', 'UI自动化'),
    ('app', 'APP自动化'),
    ('mock', 'Mock服务'),
]
category       = CharField(max_length=10, choices=CATEGORY_CHOICES, default='core')
# 注意：Phase 0 以 ADD COLUMN ... DEFAULT 'core' NOT NULL 执行，MySQL 会自动将现有主项目标记为 core，无需额外数据迁移。

# status：扩展一个 not_started，覆盖 Api/Ui/App 的 NOT_STARTED
# STATUS_CHOICES 新增 ('not_started','未开始')，保留 active/paused/completed/archived
start_date     = DateField(null=True, blank=True)
end_date       = DateField(null=True, blank=True)

# 仅接口项目用
project_type   = CharField(max_length=20, choices=[('HTTP','HTTP'),('WEBSOCKET','WebSocket')], null=True, blank=True)

# 仅 UI 项目用（原 UiProject.base_url 必填 → 迁移时填入；前端统一页对 category='ui' 仍须校验必填，见 §4 Phase 5）
ui_base_url    = URLField(null=True, blank=True)

# 仅 Mock 项目用（原 MockProject.* 字段，URL 契约硬约束）
project_key    = CharField(max_length=64, unique=True, null=True, blank=True,
                           help_text='仅 category=mock 时有效；用于 /mock/<project_key>/ 对外 URL')
mock_base_url  = CharField(max_length=500, blank=True, default='',
                           help_text='仅 category=mock 时有效；未匹配路由的转发地址')
cors_enabled   = BooleanField(default=True, help_text='仅 category=mock 时有效')
is_public      = BooleanField(default=True, help_text='仅 category=mock 时有效；true=允许匿名访问')
```

**本期明确采用「主表全吸收」，不另建扩展表**（原 v1 提及的 `MockProjectProfile` 1:1 表方案 C 思路已删除，避免与"删 4 表、彻底统一"的方案 B 定义冲突）。
非 Mock 项目这些字段保持 NULL/默认值，不影响现有 11 处引用逻辑。

**`project_key` 自动生成逻辑（从 `MockProject` 迁移到主 `Project`）**：

```python
def generate_project_key(self):
    """生成全局唯一的 Mock 项目标识（仅 category='mock' 有意义）"""
    if self.category != 'mock':
        return None
    key = uuid.uuid4().hex[:12]
    while Project.objects.filter(project_key=key).exists():
        key = uuid.uuid4().hex[:12]
    return key

def save(self, *args, **kwargs):
    if self.category == 'mock' and not self.project_key:
        self.project_key = self.generate_project_key()
    super().save(*args, **kwargs)
```

> 注意：`generate_project_key` 内的唯一性检查从 `MockProject.objects...` 改为 `Project.objects.filter(project_key=key)`，覆盖全表。
> 数据迁移中历史 `MockProject.project_key` 为空时，须显式调用等价逻辑生成唯一 key（见 §5 草图 `_gen_key`）。

### 1.2 删除 4 张业务项目表

`ApiProject` / `UiProject` / `AppProject` / `MockProject` 模型整体移除；其业务子表（见 §4）的
`project` 字段改为 `ForeignKey('projects.Project', on_delete=CASCADE, related_name=<全局唯一>)`。

---

## 2. 三个语义冲突的解决规则（必须统一）

### 2.1 `status` 枚举不兼容
| 来源 | 原枚举 | 映射到主表 |
|---|---|---|
| 主表 | active / paused / completed / archived | 保持 |
| Api/Ui/App | NOT_STARTED / IN_PROGRESS / COMPLETED | NOT_STARTED→**not_started**(新增) / IN_PROGRESS→**active** / COMPLETED→**completed** |
| Mock | ACTIVE / INACTIVE | ACTIVE→**active** / INACTIVE→**paused** |

各批数据迁移统一使用如下 `STATUS_MAP`（键为旧字面量，值为新枚举）：

```python
# Api / Ui / App 项目（N3：Api/Ui/App 三批 data 迁移一律用此字典）
STATUS_MAP_API_UI_APP = {
    'NOT_STARTED': 'not_started',
    'IN_PROGRESS': 'active',
    'COMPLETED':   'completed',
}
# Mock 项目
STATUS_MAP_MOCK = {
    'ACTIVE':   'active',
    'INACTIVE': 'paused',
}
```

主表 `STATUS_CHOICES` 必须**先**加 `not_started` 再跑数据迁移。

> **⚠️ 代码侧同步改写（易遗漏）**：所有读取原 status 字面量的代码必须同步改为主表枚举。
> 最关键：`apps/mock_server/engine.py` 的 `handle_mock_request` 中 `if project.status != 'ACTIVE': return 403`
> 必须改为 `if project.status != 'active': return 403`（漏改会导致**所有 Mock 返回 403**）。
> 迁移前请全局搜索 `'ACTIVE'` / `'NOT_STARTED'` / `'IN_PROGRESS'` / `'COMPLETED'` 等旧字面量。

### 2.2 `members` 角色表达不一致
- 主表：`members = M2M(User, through=ProjectMember)`，含 `role`（owner/admin/developer/tester/viewer）。
- 业务表：裸 `M2M(User)`，仅有"是否成员"。
- **规则**：业务表 `members.all()` 迁移为 `ProjectMember(project=new_p, user=u, role='tester')`；
  业务表 `owner` 单独建一条 `ProjectMember(role='owner')`，并**排除**已作为成员的重复（靠 `unique_together(project,user)` 兜底，**已核实主表 `ProjectMember` 确实存在此约束**）。
- **角色体系统一**：合并后所有业务类型（api/ui/app/mock）的成员共享同一 `ProjectMember` 表，角色体系统一为 `owner/admin/developer/tester/viewer`；
  原业务项目"裸成员"统一映射为 `tester`，原 `owner` 映射为 `owner`。前端成员管理统一走主项目页的 `ProjectMember` 编辑。

### 2.3 `created_at` 可写性差异
- 业务表 `created_at = auto_now_add`（不可改）；主表 `created_at = default=timezone.now`（可覆写，**已核实主表非 `auto_now_add`**）。
- **规则**：数据迁移用 `Project.objects.create(..., created_at=原值 or timezone.now())` **逐条创建**（注意：`bulk_create` 不会触发 `save()`，且无法逐条覆写 `created_at` 语义，故主项目一律用 `create`）；
  主表不会自动覆盖（非 auto_now），原 `created_at` 值得以保留。**空值兜底（N2）**：历史 `created_at` 若为 `NULL` 则用 `timezone.now()`，否则 `Project.objects.create` 会因 `created_at` 非空字段报 `IntegrityError`。`updated_at` 允许刷新为新时间。
- **owner 非空（N5）**：主表 `owner` 为 `ForeignKey(User)` 不可空。若业务表 `owner` 历史为 `NULL`，`create()` 会失败。迁移前须查各业务表 `owner_id IS NULL`（见 §9），迁移时用 `owner = mp.owner or mp.created_by or <fallback_user>` 兜底（fallback 取项目创建人或超管）；若无任何兜底则跳过该主项目成员创建并记日志。

---

## 3. 总体分批路线（v4：**消除分批空窗**）

> **v4 关键修正（N1）**：原 v3 把"前端 5 页合并"全放 Phase 5，但 Phase 1–4 后端已删业务项目模型、撤 `ApiProjectViewSet`/路由，
> 导致前端旧项目页调旧接口 → 中途全部 404、且"创建业务项目"入口空窗。
> v4 改为：**前端统一入口骨架在 Phase 0 之后即具备（列表+创建，按 category 分）**；
> **Phase 1–4 每批在删后端模型的同时，把对应的前端旧项目页改为"跳转/复用统一页"**，保证"删后端即同步改前端"，全程无 404、无创建空窗。

```
Phase 0    准备：备份 + 扩展主表字段 + 统一 status 枚举 + 通用迁移工具
Phase 0.5  前端统一入口骨架（统一项目管理页：按 category 列表 + 创建各类型项目；序列化器接受 category）
Phase 1    App 自动化（后端删 AppProject + 数据迁移） + 前端 app 项目页改指统一页
Phase 2    接口测试（后端删 ApiProject + 数据迁移 + project_type 过滤改造） + 前端 api 项目页改指统一页
Phase 3    UI 自动化（后端删 UiProject + 数据迁移 + ui_base_url） + 前端 ui 项目页改指统一页
Phase 4    Mock 服务（最后，data + delete 两批 + project_key/鉴权改写） + 前端 mock 项目页改指统一页
Phase 5    收尾：『项目管理』入口并入配置中心菜单（1 项，非顶层独立模块）、删除 4 个业务模块菜单里的散落入口、4 个旧前端项目页降级为重定向页、统一页各类型字段编辑区完整化
Phase 6    验证 + 清理（DROP 旧表、删死代码）
```

**每批内部统一步骤（顺序不可颠倒）**：

1. **后端模型**：业务子表 `project` 改指向主 `Project`（**必须规划全局唯一的 `related_name`**，见各批清单；各批已比对主表现有 `related_name`（testcases/reports/environments/test_runs/requirement_documents 等）无冲突）；移除业务项目模型；生成 schema 迁移。
2. **全局引用替换**：`grep -rn "ApiProject\|UiProject\|AppProject\|MockProject" apps/`（含 `views.py`/`serializers.py`/`permissions.py`/`utils.py` 的直接 import 与类型注解），逐一改为对 `Project` 的引用；
   **并覆盖（N4）**：① `serializers.py` 中**嵌套序列化器**（nested serializer）对业务项目模型的直接引用（如 `ApiProjectSerializer` 作为字段）；② 任何读取业务项目独有字段（如 `project_type`、`base_url`）的序列化器/视图逻辑，统一改查主表字段。
3. **数据迁移**（独立 migration）：旧项目→主表 + 业务子表 `project_id` 改写（按 old_id 遍历 UPDATE，见 §5）+ 成员/状态/时间映射。各批 data 草图见 §5（N3 已补全）。
4. **后端视图/序列化器**：移除业务项目独立 ViewSet/路由；业务子表的"按项目过滤"改查主表（含 `project_type` 等独有字段过滤，见 Phase 2）。
5. **前端同步改造（N1，随批）**：对应旧前端项目页改为"跳转/复用统一页"，不再独立调旧接口；api 模块 `project` 过滤参数改为主表 id。保证本批后端删模型后前端不 404。
6. **Mock 专项**（仅 Phase 4）：见 §4 Phase 4。
7. **测试**：跑该 app 单元测试 + 该类型接口冒烟。
8. **暂不 DROP 旧表**（留在库里便于回滚核查），待全量验证稳定后由 Phase 6 统一清理。

---

## 4. 各批影响文件清单（精确路径）

> 每段含「`related_name` 去重清单」与「全局 grep 替换」两项必做动作；并标注与现有主表 `related_name` 无冲突。

### Phase 0 — 准备
- `apps/projects/models.py`（§1.1 扩展字段 + `generate_project_key()` + `save()` 重写）
- `apps/projects/migrations/00xx_project_extend_fields.py`（schema 迁移，category 用 DEFAULT 'core' NOT NULL）
- `apps/projects/migrations/00xx_unify_status_choices.py`（主表加 `not_started`）
- 新增 `apps/projects/management/commands/_migrate_projects_common.py`（可复用映射工具，或直接写在各批 RunPython 内）

### Phase 0.5 — 前端统一入口骨架（N1：先于后端删模型具备）
- `frontend/src/views/projects/ProjectList.vue`：升级为统一项目管理入口雏形，先具备
  - **按 category 列表**（core/api/ui/app/mock 各自可筛选/标签）
  - **创建各类型项目**（接受 `category` + 对应字段：api→`project_type`、ui→`ui_base_url` 必填、mock→`project_key/is_public/cors`）
  - 此时 4 个旧业务项目页仍保留并指向各自后端（尚未删），统一页与旧页并行存在，无空窗
- `apps/projects/serializers.py`：`ProjectSerializer` 加入 `category`（创建时按用户所选类型赋值；原有主项目保持 `core`）
- `frontend/src/api/projects.js`：统一页接口对接主表（列表带 `?category=` 过滤）

### Phase 1 — App 自动化（后端 + 前端同步）
- `apps/app_automation/models.py`：删 `AppProject`；以下 4 个模型的 `project` → 主 `Project`：
  - `AppElement` → `related_name='app_elements'`
  - `AppTestSuite` → `related_name='app_test_suites'`
  - `AppTestCase` → `related_name='app_test_cases'`
  - `AppScheduledTask` → `related_name='app_scheduled_tasks'`
- `grep` 替换：`grep -rn "AppProject" apps/app_automation/`（含 serializers 嵌套引用，N4）
- `apps/app_automation/serializers.py`、`views.py`、`urls.py`（移除 `AppProjectViewSet`/路由）
- `apps/app_automation/migrations/00xx_*.py`（schema + data，见 §5 App 草图）
- **前端同步（N1）**：`frontend/src/views/app-automation/projects/ProjectList.vue` 改为跳转/复用统一页，不再调 `/app-automation/.../projects/` 旧接口；`frontend/src/api/app-automation.js` 项目过滤改主表 id

### Phase 2 — 接口测试（后端 + 前端同步）
- `apps/api_testing/models.py`：删 `ApiProject`；以下 3 个模型的 `project` → 主 `Project`（保留 `project_type` 落到主表）：
  - `ApiCollection` → `related_name='api_collections'`
  - `api_testing.Environment` → `related_name='api_environments'`
  - `ApiTestSuite` → `related_name='api_test_suites'`
- `grep` 替换：`grep -rn "ApiProject" apps/api_testing/`（含嵌套序列化器 N4）
- `apps/api_testing/serializers.py`、`views.py`、`urls.py`
- **`project_type` 过滤改造**：原 `ApiCollection`/`Environment` 列表按 `ApiProject.project_type` 过滤的视图/序列化器逻辑，合并后须改查主表 `Project.project_type`（如 `Project.objects.filter(project_type=...)` 或序列化器 `project__project_type`）。
- `apps/api_testing/migrations/00xx_*.py`（schema + data，见 §5 Api 草图）
- **前端同步（N1）**：`frontend/src/views/api-testing/ProjectManagement.vue` 改复用统一页；`frontend/src/api/api-testing.js` 项目过滤改主表 id

### Phase 3 — UI 自动化（引用最多，后端 + 前端同步）
- `apps/ui_automation/models.py`：删 `UiProject`；以下 12 个模型的 `project` → 主 `Project`（原 `base_url` 迁入主表 `ui_base_url`）：
  - `ElementGroup` → `related_name='ui_element_groups'`
  - `Element` → `related_name='ui_elements'`
  - `TestScript` → `related_name='ui_test_scripts'`
  - `PageObject` → `related_name='ui_page_objects'`
  - `TestSuite` → `related_name='ui_test_suites'`
  - `TestExecution` → `related_name='ui_executions'`
  - `TestCase` → `related_name='ui_test_cases'`
  - `RecordingSession` → `related_name='ui_recording_sessions'`
  - `TestCaseExecution` → `related_name='ui_test_case_executions'`
  - `UiScheduledTask` → `related_name='ui_scheduled_tasks'`（原无 related_name，本次补）
  - `AICase` → `related_name='ui_ai_cases'`
  - `AIExecutionRecord` → `related_name='ui_ai_execution_records'`
- `grep` 替换：`grep -rn "UiProject" apps/ui_automation/`（含嵌套序列化器 N4；注意 `UiProject` 与 `TestProject`/字段名 `project` 区分）
- `apps/ui_automation/serializers.py`、`views.py`、`urls.py`
- `apps/ui_automation/migrations/00xx_*.py`（schema + data，见 §5 Ui 草图）
- **前端同步（N1）**：`frontend/src/views/ui-automation/projects/ProjectList.vue` 改复用统一页；`frontend/src/api/ui-automation.js` 项目过滤改主表 id

### Phase 4 — Mock 服务（URL 契约，最后，拆两批，后端 + 前端同步）
- **4a. 数据迁移批**（旧 `MockProject` 表仍在）：
  - `apps/mock_server/models.py`：`MockRoute`/`MockLog.project` → 主 `Project`：
    - `MockRoute` → `related_name='mock_routes'`
    - `MockLog` → `related_name='mock_logs'`
  - `apps/mock_server/migrations/00xx_merge_mock_data.py`：旧 `MockProject` → 主 `Project`（`project_key/cors_enabled/is_public/base_url` 迁入主表；`project_key` 为空则生成唯一 key 保 URL 契约；业务子表 `project_id` 按 old_id 遍历 UPDATE 改写，见 §5 Mock 草图）
  - `grep` 替换：`grep -rn "MockProject" apps/mock_server/`
- **4b. 模型删除批**（数据已迁完，再删模型）：
  - `apps/mock_server/models.py`：移除 `MockProject` 模型
  - `apps/mock_server/migrations/00xx_delete_mock_project.py`：`DeleteModel('MockProject')`
- **Mock 逻辑改写**（与 4a/4b 同期，须同步）：
  - `apps/mock_server/views.py`：`MockAccessPermission.has_permission` 与 `mock_handler` 改用
    `Project.objects.filter(project_key=..., category='mock')`
  - `apps/mock_server/engine.py`：`handle_mock_request` 查主表 `category='mock'`；
    **`if project.status != 'ACTIVE'` → `if project.status != 'active'`**（§2.1 警告项）
  - `apps/mock_server/serializers.py`、`urls.py`（管理 API 的 projects 端点移除，业务改查主项目）
  - `backend/urls.py`：`mock/<project_key>/...` 路由**保持不变**（handler 内部查主表即可）
- **前端同步（N1）**：`frontend/src/views/mock-server/RouteManagement.vue`（及日志页）：项目下拉数据源改查主表 `category='mock'`；`frontend/src/views/mock-server/ProjectManagement.vue` 改复用统一页；`frontend/src/api/mock-server.js` 项目过滤改主表 id

### Phase 5 — 收尾（无空窗后清理）

> **导航决策（2026-08-06 用户拍板，偏离 v4 文字）**：统一项目管理页 `Projects`/`ProjectDetail` 路由挂在**顶层 `/projects`**（从 `/ai-generation/projects` 上移，避免路由名冲突），但**侧栏入口只放在「配置中心」**（`currentModule` 对 `/projects` 返回 `'configuration'`，侧栏停留配置中心、面包屑显示「配置中心 / 项目管理」）。**不再**设顶层独立『项目管理』模块，也**不再**在 ai-generation / api-testing / ui-automation / app-automation / mock-server 五个业务模块的菜单里放『项目管理』快捷项；配置中心定位为"系统/项目类配置中枢"。

- `frontend/src/layout/index.vue`：
  - 配置中心 `<template>` 顶部新增 1 个「项目管理」菜单项（`index="/projects"`，指向统一页）；
  - **移除** 6 处散落入口：顶层 ai-generation 的 `/projects`、以及 api-testing/ui-automation/app-automation/mock-server 各自的 `/projects?category=<type>`，并删除原 `<template v-else-if="currentModule==='projects'">` 顶层模块；
  - `currentModule` 逻辑对 `route.path.startsWith('/projects')` 返回 `'configuration'`（非 `'projects'`）。
- 4 个旧前端项目管理页降级为**重定向页**（保留、无害）：`api-testing/ProjectManagement.vue`、`ui-automation/projects/ProjectList.vue`、`app-automation/projects/ProjectList.vue`、`mock-server/ProjectManagement.vue` 统一 redirect 到 `/projects?category=<type>`；可留作兼容或后续删除。
- `frontend/src/views/projects/ProjectList.vue`：统一页各类型字段编辑区完整化
  - **主 `Project` 序列化器须接受 `category` 字段**（Phase 0.5 已加）
  - **Ui `base_url` 必填校验保留**：统一页对 `category='ui'` 的 `ui_base_url` 强制必填（原 `UiProject.base_url` 必填语义不能丢）
  - **选择器按 category 过滤**（避免下拉混杂多类型）：pipeline、AI 用例生成等选 `project` 的业务，须按自身需要的 `category` 过滤（如 pipeline 选 `core`、Api 集合选 `api`、Mock 路由选 `mock`），统一页创建/编辑除外
- `frontend/src/api/{projects,api-testing,ui-automation,app-automation,mock-server}.js`：业务接口的项目过滤参数统一为 `project=<主表id>`（Phase 1–4 已部分改，此处收尾）

### Phase 6 — 清理（单列发布窗口）
- 各 app 的 cleanup migration：`DROP TABLE api_projects / ui_projects / app_projects / mock_projects`
- 全量 `manage.py check` + `vite build`

---

## 5. 迁移脚本草图（数据迁移核心逻辑，v4 修订）

> **v4 修订要点**：
> 1. 主项目一律用 `Project.objects.create()`（逐条，触发 `save()` 生成 key、显式传 `created_at`），**不用 `bulk_create`**；
> 2. 业务子表 `project_id` 改写**按 old_id 遍历 `filter().update()`**，不把 `id_map` 载入内存、不逐条 `save`（避免大表 `mock_logs`/`ui_test_case_executions` OOM 或极慢）；
> 3. 历史 `MockProject.project_key` 为空时显式生成唯一 key（保 URL 契约）；
> 4. **N2 空值兜底**：`created_at=原值 or timezone.now()`、`owner=原值 or 兜底`；
> 5. **N3 补全** Api/Ui/App 三批 data 草图（Mock 草图保留）；
> 6. **N6 信号提醒**：`update()` 不触发 `save()` 与 `post_save` 信号，子表若有依赖信号（缓存/索引/审计）须评估并在迁移后批量重算。

### 5.0 公共约定

```python
from django.db import migrations
from django.utils import timezone   # N2
import uuid

STATUS_MAP_API_UI_APP = {'NOT_STARTED':'not_started','IN_PROGRESS':'active','COMPLETED':'completed'}
STATUS_MAP_MOCK       = {'ACTIVE':'active','INACTIVE':'paused'}

def _gen_key(Project):
    """生成全局唯一 Mock key（等价于主表 Project.generate_project_key 逻辑）"""
    while True:
        key = uuid.uuid4().hex[:12]
        if not Project.objects.filter(project_key=key).exists():
            return key
```

### 5.1 App 批 data 草图（N3 补全）

```python
# apps/app_automation/migrations/00xx_merge_app_data.py
def forwards(apps, schema_editor):
    AppProject = apps.get_model('app_automation', 'AppProject')
    Project = apps.get_model('projects', 'Project')
    ProjectMember = apps.get_model('projects', 'ProjectMember')
    sub_models = [apps.get_model('app_automation', m) for m in
                  ['AppElement','AppTestSuite','AppTestCase','AppScheduledTask']]
    id_map = {}
    for ap in AppProject.objects.all():
        owner = ap.owner or ap.created_by          # N5 兜底
        new_p = Project.objects.create(
            name=ap.name, description=ap.description,
            status=STATUS_MAP_API_UI_APP.get(ap.status, 'active'),
            owner=owner, category='app',
            start_date=ap.start_date, end_date=ap.end_date,
            created_at=ap.created_at or timezone.now(),   # N2 兜底
        )
        if owner:
            ProjectMember.objects.get_or_create(project=new_p, user=owner, defaults={'role':'owner'})
        for u in ap.members.all():
            if owner and u.id == owner.id:
                continue
            ProjectMember.objects.get_or_create(project=new_p, user=u, defaults={'role':'tester'})
        id_map[ap.id] = new_p.id
    # 业务子表 project_id 改写：按 old_id 遍历 UPDATE（N6：不触发 save/信号）
    for old_id, new_id in id_map.items():
        for M in sub_models:
            M.objects.filter(project_id=old_id).update(project_id=new_id)
```

### 5.2 Api 批 data 草图（N3 补全）

```python
# apps/api_testing/migrations/00xx_merge_api_data.py
def forwards(apps, schema_editor):
    ApiProject = apps.get_model('api_testing', 'ApiProject')
    Project = apps.get_model('projects', 'Project')
    ProjectMember = apps.get_model('projects', 'ProjectMember')
    sub_models = [apps.get_model('api_testing', m) for m in
                  ['ApiCollection','Environment','ApiTestSuite']]
    id_map = {}
    for ap in ApiProject.objects.all():
        owner = ap.owner or ap.created_by
        new_p = Project.objects.create(
            name=ap.name, description=ap.description,
            status=STATUS_MAP_API_UI_APP.get(ap.status, 'active'),
            owner=owner, category='api',
            project_type=ap.project_type,        # 独有字段落主表
            start_date=ap.start_date, end_date=ap.end_date,
            created_at=ap.created_at or timezone.now(),
        )
        if owner:
            ProjectMember.objects.get_or_create(project=new_p, user=owner, defaults={'role':'owner'})
        for u in ap.members.all():
            if owner and u.id == owner.id:
                continue
            ProjectMember.objects.get_or_create(project=new_p, user=u, defaults={'role':'tester'})
        id_map[ap.id] = new_p.id
    for old_id, new_id in id_map.items():
        for M in sub_models:
            M.objects.filter(project_id=old_id).update(project_id=new_id)
```

### 5.3 Ui 批 data 草图（N3 补全）

```python
# apps/ui_automation/migrations/00xx_merge_ui_data.py
def forwards(apps, schema_editor):
    UiProject = apps.get_model('ui_automation', 'UiProject')
    Project = apps.get_model('projects', 'Project')
    ProjectMember = apps.get_model('projects', 'ProjectMember')
    sub_models = [apps.get_model('ui_automation', m) for m in
                  ['ElementGroup','Element','TestScript','PageObject','TestSuite',
                   'TestExecution','TestCase','RecordingSession','TestCaseExecution',
                   'UiScheduledTask','AICase','AIExecutionRecord']]
    id_map = {}
    for up in UiProject.objects.all():
        owner = up.owner or up.created_by
        new_p = Project.objects.create(
            name=up.name, description=up.description,
            status=STATUS_MAP_API_UI_APP.get(up.status, 'active'),
            owner=owner, category='ui',
            ui_base_url=up.base_url,            # 独有字段落主表
            start_date=up.start_date, end_date=up.end_date,
            created_at=up.created_at or timezone.now(),
        )
        if owner:
            ProjectMember.objects.get_or_create(project=new_p, user=owner, defaults={'role':'owner'})
        for u in up.members.all():
            if owner and u.id == owner.id:
                continue
            ProjectMember.objects.get_or_create(project=new_p, user=u, defaults={'role':'tester'})
        id_map[up.id] = new_p.id
    for old_id, new_id in id_map.items():
        for M in sub_models:
            M.objects.filter(project_id=old_id).update(project_id=new_id)
```

### 5.4 Mock 批 data 草图（保留 v3，补 N2 兜底）

```python
# apps/mock_server/migrations/00xx_merge_mock_data.py
def forwards(apps, schema_editor):
    MockProject    = apps.get_model('mock_server', 'MockProject')   # 旧表（4a 批中仍可用）
    Project        = apps.get_model('projects', 'Project')
    ProjectMember  = apps.get_model('projects', 'ProjectMember')
    MockRoute      = apps.get_model('mock_server', 'MockRoute')
    MockLog        = apps.get_model('mock_server', 'MockLog')

    id_map = {}
    for mp in MockProject.objects.all():
        # project_key 为空则生成唯一 key，保 /mock/<key>/ URL 契约不变
        key = mp.project_key or _gen_key(Project)
        owner = mp.owner or mp.created_by            # N5 兜底
        new_p = Project.objects.create(
            name=mp.name,
            description=mp.description,
            status=STATUS_MAP_MOCK.get(mp.status, 'active'),
            owner=owner,
            category='mock',
            project_key=key,                 # 原值保留；空则生成
            mock_base_url=mp.base_url,
            cors_enabled=mp.cors_enabled,
            is_public=mp.is_public,
            created_at=mp.created_at or timezone.now(),   # N2 兜底
        )
        if owner:
            ProjectMember.objects.get_or_create(project=new_p, user=owner, defaults={'role':'owner'})
        for u in mp.members.all():
            if owner and u.id == owner.id:
                continue
            ProjectMember.objects.get_or_create(project=new_p, user=u, defaults={'role':'tester'})
        id_map[mp.id] = new_p.id

    # 业务子表 project_id 改写：按 old_id 遍历直接 UPDATE（不载入内存、不触发 save/信号）
    for old_id, new_id in id_map.items():
        MockRoute.objects.filter(project_id=old_id).update(project_id=new_id)
        MockLog.objects.filter(project_id=old_id).update(project_id=new_id)

def backwards(apps, schema_editor):
    # ⚠️ 仅用于开发期演练：删除本批新建的主项目（category='mock'）。
    # 注意：业务子表（MockRoute/MockLog）的 project_id 已改写为新主项目 id，
    # 本 reverse 无法可靠将其复原回旧 MockProject（id_map 已丢失），会留下孤儿数据。
    # 生产环境回滚一律走 §6 的全量 mysqldump 恢复，不要依赖此 reverse_code。
    Project = apps.get_model('projects', 'Project')
    Project.objects.filter(category='mock').delete()
```

> 要点：
> - **schema 迁移必须先于 data 迁移**完成（主表扩展字段、业务子表 `project` 改指向已生效）。
> - 业务子表 `project_id` 改写用 `filter(project_id=old_id).update(project_id=new_id)`，百万级大表也安全（逐批小事务 UPDATE）。
> - **`reverse_code` 仅开发期演练用**；生产回滚必须走 §6 全量备份（外键改指向后单批 `migrate` 回滚不可靠）。
> - **N6**：`update()` 不触发模型 `save()` 与 `post_save` 信号。若业务子表挂有依赖信号的副作用（如缓存失效、全文索引、审计日志、异步任务），须于迁移后在数据层批量补偿（或临时禁用信号后手动重算）。动手前请核查各子表的 `post_save`/`post_delete` 信号注册。

---

## 6. 回滚预案（修订版）

| 层级 | 措施 |
|---|---|
| **全量备份（强制）** | Phase 0 执行 `mysqldump testhub > backup_before_unify_$(date +%F).sql`；**每一批迁移前再次全量备份**（mysqldump 为逻辑全量，非增量）。 |
| **单批回滚定位** | 每批 data migration 带 `reverse_code`，但**仅用于开发/预发环境演练**；因外键已改指向、`id_map` 丢失，无法在生产可靠复原业务子表 `project_id`（见 §5 注释）。 |
| **生产回滚 = 全量恢复** | 任一阶段出问题：`mysql testhub < backup_before_unify_*.sql` 全量还原到最近备份点（会丢失备份后的其他新数据，故每批前必须备份）。 |
| **旧表保留策略** | 4 张旧业务项目表在 Phase 1–4 **不立即 DROP**，仅停止写入；保留至 Phase 6 全量验证通过后再统一清理，期间可随时核对/回滚。 |
| **前端过渡（v4 强化）** | 因 Phase 0.5 已先建统一页、Phase 1–4 每批前端同步改指统一页，**不存在后端已删而前端仍调旧接口的空窗**；Phase 5 删除 4 旧前端页前统一页已完全承载，回滚时只需恢复对应前端文件 + 后端备份。 |
| **灾难恢复** | 数据库损坏：从最近 `mysqldump` 还原。 |
| **核心表保护** | 主 `Project` 仅**新增可空字段**，不删不改既有字段，11 处既有引用零影响。 |
| **Phase 6 DROP 窗口** | 旧表 DROP 后不可 reverse，依赖全量备份；须在确认稳定后**单独发布窗口**执行，且 DROP 前再次 `mysqldump`。 |

---

## 7. 风险与缓解

| 风险 | 等级 | 缓解 |
|---|---|---|
| 动核心主表（被 11 模型引用） | 中 | 仅加可空字段，既有引用零改动；每批前后跑 `manage.py check` + 单元测试 |
| **`related_name` 全局冲突导致 migrate 失败** | **高** | 各业务子表 `related_name` 已规划全局唯一（§4 每批清单，带 app_/api_/ui_/mock_ 前缀），并已比对主表现有 related_name（testcases/reports/environments/test_runs/requirement_documents 等）无冲突；migrate 前 `manage.py check` 必报 clashing |
| **Mock `status` 字面量遗漏 → 所有 Mock 返回 403** | **高** | `engine.py` 的 `!= 'ACTIVE'` 必须改为 `!= 'active'`；迁移前全局搜旧字面量（§2.1） |
| Mock `project_key` URL 契约失效 | 高 | Phase 4 最后做；`project_key` 原值搬入主表并保留 `unique`；空值迁移时显式生成（§5 `_gen_key`）；`generate_project_key` 迁到主表；`mock_handler` 改查主表 `category='mock'`；迁移后立即用旧外链回归 |
| **分批空窗（后端删模型后前端 404 / 创建空窗）** | **高（v3 缺陷，v4 已修）** | Phase 0.5 先建统一页（列表+创建按 category）；Phase 1–4 每批前端旧项目页同步改指统一页；全程无 404、无创建空窗（N1） |
| `status` 映射错乱 | 中 | §2.1 字典映射（已补全 Api/Ui/App/Mock 四套）；迁移后抽样核对计数（旧表行数 == 主表新增行数） |
| **大表 `project_id` 改写 OOM/极慢** | **中** | v3 改用"按 old_id 遍历 `filter().update()`"（§5），不载入内存、不逐条 save；`mock_logs`/`ui_test_case_executions` 等大表安全 |
| **大表 `ALTER`/`UPDATE` 锁表** | **中** | 评估行数（§9）；大表（mock_logs、ui_test_case_executions 等）用在线 DDL（gh-ost/pt-osc）或业务低峰；或按主键切片分批 `UPDATE` |
| **业务子表 `update()` 不触发信号（N6）** | **中** | 迁移前核查子表 `post_save` 信号注册；迁移后批量补偿（缓存/索引/审计） |
| **`created_at`/`owner` 空值导致 create 失败（N2/N5）** | **中** | `created_at or timezone.now()`、`owner or 兜底`；迁移前查 `owner_id IS NULL` 与 `created_at IS NULL`（§9） |
| 前端 5 页合并引发回归 | 中 | Phase 0.5+Phase 5 分阶段；Playwright 冒烟覆盖统一页 |
| 数据量未知导致迁移超时 | 低 | Phase 0 先 `SELECT COUNT(*)` 各业务表，评估迁移窗口 |
| 大表 `bulk_create` 主键/自增冲突 | 低 | 主项目用 `create`（非 bulk_create）；先统计各表行数（见 §9 前置检查） |

---

## 8. 验证方案

1. **静态**：每批 `python manage.py check --settings=backend.settings`（0 issues，重点确认无 related_name clashing）。
2. **单元**：`manage.py test <app> --settings=backend.settings`（SQLite :memory:，不依赖 MySQL）。
3. **数据一致性**：迁移后 `SELECT COUNT(*) FROM projects WHERE category IN ('api','ui','app','mock')` 的增量 == 各旧表 `COUNT(*)` 之和；抽样比对 `name/owner/created_at/project_key`。
4. **接口冒烟（curl + token）**：
   - 统一页能列出全部 `category` 的项目（Phase 0.5 起即可验证）；
   - 用同一主项目可创建 api collection / ui script / mock route 等（验证统一归属）；
   - Mock 旧外链 `/mock/<project_key>/` 仍 200（公开）/`401`（私有匿名）；
   - 成员/权限在前端统一页可编辑。
5. **前端**：`vite build` 通过；Playwright 统一项目管理页冒烟 15/15。

---

## 9. 执行前置检查（动手前必须做）

```
# 0) 两项前提双保险确认（已实地核实成立，动手前再次确认无回归）
#   - 主表 created_at 为 default=timezone.now（非 auto_now_add）→ 保留原时间可行
#   - ProjectMember 有 unique_together=['project','user'] → 成员去重兜底成立
grep -n "created_at" apps/projects/models.py        # 应看到 default=timezone.now
grep -n "unique_together" apps/projects/models.py    # 应看到 ['project','user']

# 1) 统计各业务项目表与业务子表行数，评估迁移窗口与回滚容量
SELECT 'api_projects' t, COUNT(*) n FROM api_projects;
SELECT 'ui_projects' t, COUNT(*) n FROM ui_projects;
SELECT 'app_projects' t, COUNT(*) n FROM app_projects;
SELECT 'mock_projects' t, COUNT(*) n FROM mock_projects;
SELECT 'mock_routes' t, COUNT(*) n FROM mock_routes;
SELECT 'mock_logs' t, COUNT(*) n FROM mock_logs;          -- 大表，关注锁表
SELECT 'ui_test_case_executions' t, COUNT(*) n FROM ui_test_case_executions;  -- 大表

# 1b) 空值兜底前置检查（N2/N5）：业务表 owner / created_at 是否含 NULL
SELECT 'app_projects' t, COUNT(*) n FROM app_projects WHERE owner_id IS NULL OR created_at IS NULL;
SELECT 'api_projects' t, COUNT(*) n FROM api_projects WHERE owner_id IS NULL OR created_at IS NULL;
SELECT 'ui_projects'  t, COUNT(*) n FROM ui_projects  WHERE owner_id IS NULL OR created_at IS NULL;
SELECT 'mock_projects' t, COUNT(*) n FROM mock_projects WHERE owner_id IS NULL OR created_at IS NULL;

# 2) 校验 project_key 唯一性（迁移硬约束）
SELECT project_key, COUNT(*) c FROM mock_projects GROUP BY project_key HAVING c>1;
-- 2b) 校验是否有 project_key 为空的 Mock 项目（空则迁移时 _gen_key 生成）
SELECT COUNT(*) FROM mock_projects WHERE project_key IS NULL OR project_key='';
```

```bash
# 3) 统计四个业务项目模型类的全量引用（含 views/serializers/permissions/utils 直接 import）
grep -rn "ApiProject\|UiProject\|AppProject\|MockProject" apps/ | wc -l
grep -rn "ApiProject\|UiProject\|AppProject\|MockProject" apps/
# 3b) 嵌套序列化器 / 字段引用检查（N4）：确认是否还有对业务项目模型的 nested 引用或独有字段读取
grep -rn "ApiProjectSerializer\|UiProjectSerializer\|MockProjectSerializer\|project_type\|base_url" apps/
# 4) 搜索旧 status 字面量，确认需同步改写处
grep -rn "'ACTIVE'\|'NOT_STARTED'\|'IN_PROGRESS'\|'COMPLETED'" apps/
# 5) 前端旧项目页引用检查（N1/N4）：确认每批需改的前端文件
grep -rn "ApiProject\|UiProject\|MockProject\|AppProject" frontend/src/
```

---

## 10. 工作量估计（v4 修订：消除空窗）

| 阶段 | 后端 | 前端 | 测试 | 合计(人日) |
|---|---|---|---|---|
| Phase 0 准备 | 0.5 | 0 | 0.5 | 1 |
| Phase 0.5 统一页骨架 | 0.5 | 2 | 0.5 | 3 |
| Phase 1 App | 1 | 0.5 | 0.5 | 2 |
| Phase 2 Api | 1 | 0.5 | 0.5 | 2 |
| Phase 3 UI | 2 | 1 | 1 | 4 |
| Phase 4 Mock | 2 | 1 | 1 | 4 |
| Phase 5 收尾（菜单合并+删旧页+字段区） | 0.5 | 3.5 | 0.5 | 4.5 |
| Phase 6 验证清理 | 0.5 | 0.5 | 1 | 2 |
| **合计** | **8** | **9** | **5.5** | **≈22.5** |

> 较 v3（≈23 人日）：因 v4 把"前端统一页骨架"前置到 Phase 0.5（+2 人日）、各批前端同步改指（+0），
> Phase 5 收窄为纯收尾（前端 5→3.5、后端 2→0.5），总工作量基本持平（≈22.5）。
> 但**风险结构显著优于 v3**：彻底消除"后端删模型后前端 404 / 创建空窗"，每批后端+前端同步落地，可逐批独立验证、独立回滚前端文件。
>
> v4 已纳入：N1 分批空窗消除、N2 created_at/owner 空值兜底、N3 四批 data 草图补全、N4 嵌套序列化器/前端字段引用覆盖、N5 owner 非空兜底、N6 update 不触发信号提醒。
> 说明：方案 B 开发量大、风险高（动核心模型 + Mock URL 契约），但能彻底消除"5 套项目"割裂。
> 若希望降低风险与工作量，可考虑折中方案 C（保留 4 张业务表、仅把 `project` FK 挂到主表作归属），
> 改动量约减半、风险显著更低，数据同样不再割裂。

---

*文档 v4（2026-08-06），基于 v3 经复审报告 `plan_project_unification_b_review_v3.md` 的 N1–N7 修正整合：*
*① **N1 消除分批空窗**：新增 Phase 0.5 统一页骨架（列表+创建按 category），Phase 1–4 每批前端旧项目页同步改指统一页，Phase 5 收窄为收尾；路线与每批步骤、§4/§6/§7/§8/§10 同步改写；*
*② **N2 空值兜底**：§2.3 与 §5 草图 `created_at=原值 or timezone.now()`，§9 加 owner/created_at NULL 前置检查；*
*③ **N3 补四批 data 草图**：§5 新增 5.1 App / 5.2 Api / 5.3 Ui 草图（含 project_type、ui_base_url 落地、STATUS_MAP_API_UI_APP），Mock 草图补 N2；*
*④ **N4 嵌套序列化器/前端字段引用**：§3 步骤2、§9 grep 命令扩展覆盖 nested serializer 与 project_type/base_url 旧字段读取、前端引用检查；*
*⑤ **N5 owner 非空兜底**：§2.3 与 §5 草图 `owner=原值 or created_by or 兜底`，§9 加 owner_id NULL 检查；*
*⑥ **N6 update 不触发信号**：§5 末尾 + §7 风险表新增"业务子表 update 不触发 post_save 信号"缓解项；*
*⑦ 工作量微调（≈23 → ≈22.5）。*

*执行状态（2026-08-06 更新）：本计划**已全量执行**——后端四批（含 Mock 最后做）+ 前端统一页 + `migrate` 真实 MySQL 库落地 + 验证全绿（`manage.py check` 0 issues / `makemigrations --check` 无差异 / 231 单测 OK / `vite build` 成功）。*
***导航偏离 v4 文字**：Phase 5 实际把『项目管理』入口放在**配置中心**菜单（顶层 `/projects` 路由、但 `currentModule` 返回 `configuration`），而非 v4 文字所写的"顶层菜单合并为 1 项"；详见 Phase 5 段首"导航决策"注。*
