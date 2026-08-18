# 方案 B 复审报告 v3

> 复审对象：`docs/plan_project_unification_b.md`（v3，2026-08-06 升级版）
> 复审方法：重读 v3 全文 + 逐行审查重写的 §5 迁移草图 + 对照 v2 复审的 11 项修正逐项核查 + 重新 grep 全工程指向主 `Project` 的 `related_name`。
> **复审结论：v3 已闭环 v2 复审的全部 11 项修正，且 §5 草图重写后逻辑正确；但复审新发现 1 个高/中优先级「分批空窗」缺陷 + 3 个中优先级 + 3 个低优先级问题。其中「分批空窗」直接影响「能否按 v3 顺序从 Phase 1 试点」，必须修。**

---

## 一、v3 对 v2 复审 11 项修正的闭环确认（全部已修 ✓）

| # | v2 复审项 | v3 落点 | 状态 |
|---|---|---|---|
| RH1 | §2.3 bulk_create 与 §5 create 矛盾 + 大表 id_map 内存 | §5 改"按 old_id 遍历 `filter().update()`"；§2.3 明确"主项目用 create、弃 bulk_create" | ✓ |
| RH2 | §5 未处理 project_key 为空 | §5 `_gen_key()` 空值生成唯一 key | ✓ |
| RM1 | §4 缺主表现有 related_name 核对 | §4 每批"已比对主表现有 related_name（testcases/reports/environments/test_runs/requirement_documents 等）无冲突" | ✓ |
| RM2 | §8.3 验证口径含原有 core | §8.3 改为 `category IN ('api','ui','app','mock')` | ✓ |
| RM3 | Phase2 缺 project_type 过滤改造 | Phase2 补"`project_type` 过滤改造"段 | ✓ |
| RM4 | §2.2 角色体系统一说明 | §2.2 补"角色体系统一"段 | ✓ |
| RM5 | Phase5 缺选择器按 category 过滤 | Phase5 补"选择器按 category 过滤" | ✓ |
| RL1 | §9 缺 created_at/unique_together 双保险 | §9 加"两项前提双保险确认" | ✓ |
| RL2 | 增量备份措辞 | §6/§9 改"每批全量备份" | ✓ |
| RL3 | core 自动回填说明 | §1.1 category 后补"ADD COLUMN DEFAULT 'core' NOT NULL 自动标记 core" | ✓ |
| RL4 | STATUS_MAP 补全 | §2.1 补全 Api/Ui/App/Mock 四套 STATUS_MAP 字典 | ✓ |

---

## 二、§5 重写后草图的逐行审查（确认无引入 bug）

逐行审查 v3 §5 `merge_mock_data` 草图：

- `Project.objects.create(...)` 会触发主表 `save()` 重写；因显式传 `project_key=key`（非空），`save()` 内 `if self.category=='mock' and not self.project_key` 为 False，不会二次生成 → **一致，无重复 key**。✓
- `apps.get_model('projects','Project')` 依赖 `dependencies=[('mock_server','00xx_schema'),('projects','00xx_extend')]`，历史 state 已含 `category/project_key/mock_base_url` 等字段，`create()` 可传这些字段 → **依赖正确**。✓
- `for old_id, new_id in id_map.items(): MockRoute.objects.filter(project_id=old_id).update(project_id=new_id)` 按旧 id 逐批小事务 UPDATE，百万级 `mock_logs` 也安全、不载内存、不触发 save → **大表安全**。✓
- `ProjectMember.objects.get_or_create(project=new_p, user=u, defaults={'role':'tester'})` + `unique_together` 兜底 → **成员去重正确**。✓
- `if u.id == mp.owner_id: continue` 避免 owner 重复建 → **正确**。✓

**草图逻辑本身正确**，未发现导致 migrate 失败或数据错误的 bug。但有两个边缘点（见 N2/N6）。

另经重新 grep 全工程 `ForeignKey('projects.Project' / ForeignKey(Project,`，确认主表现有 `related_name` 为：`owned_projects`/`joined_projects`（User 侧反向）、`requirement_documents`/`testcases`/`reports`/`environments`/`test_runs`/`projectmember_set`。新加的 `app_/api_/ui_/mock_` 前缀相关名**确无冲突**，v3 的"已核对无冲突"声明成立。✓

---

## 三、复审新发现（v3 仍存在的问题）

### N1（高/中）分批空窗：前端收敛全放 Phase 5，与后端移除路由不同步 ⚠️
v3 把"前端 5 页合并"整体放在 **Phase 5**，但 Phase 1–4 每批步骤 1、4 已**删除业务项目模型、移除 `ApiProjectViewSet`/路由、删 `AppProject` 等**。后果：
- **前端旧项目页在对应后端路由消失后仍调旧接口**（`api-testing/ProjectManagement.vue`、`app-automation/projects/ProjectList.vue` 等）→ 直到 Phase 5 才改，中间态这些页 **404/报错**。
- **"创建业务项目"入口空窗**：Phase 1–4 后端移除业务项目创建能力，但统一页（Phase 5）尚未提供新入口，用户在此期间无法创建 api/ui/app/mock 项目。

**直接影响试点可行性**：v3 建议"从 Phase 0 + Phase 1（App）试点"，但 Phase 1 后端删 `AppProject` 后，前端 `app-automation/projects/ProjectList.vue` 仍调 `/api/api-testing/...` 或 `app_projects` 路由 → 该页立即损坏。即**不能在不改前端的情况下单独试点 Phase 1**。

**修正**：把"该类型前端项目页改造"下沉到各 Phase 同步进行（Phase 1 改 app 前端页指向主表/统一入口、Phase 2 改 api…），Phase 5 仅做"5 页收口为 1 个统一页"的最终合并；或把 Phase 5（统一入口可用）**前置到 Phase 1 之前**。建议采用前者（每批前后端同步）。

### N2（中）`created_at` 空值无兜底
§5 草图 `created_at=mp.created_at` 直接透传。若历史业务项目 `created_at` 为 NULL（字段若允许），`create()` 传 None 给主表非 null 的 `created_at`（`DateTimeField` 默认 `null=False`）会**抛 IntegrityError**。建议改为 `created_at=mp.created_at or timezone.now()`（需 `from django.utils import timezone`）。

### N3（中）Api/Ui/App 批 data migration 草图缺位
§5 只给 Mock 草图，Api/Ui/App 仅以"其余同构"带过。实现者自建时易遗漏差异：① Api/Ui/App **无 `project_key`/`_gen_key`**；② 用 `STATUS_MAP_API_UI_APP`（非 Mock 字典）；③ Ui 需把原 `base_url` 迁到主表 `ui_base_url`。建议 §5 补一段"Api/Ui/App 批同构要点 + 差异清单"，或为每个 Phase 各给 3 行草图骨架。

### N4（中）nested 序列化器/前端引用旧项目字段未覆盖
各 Phase 步骤 4 仅提"按项目过滤改查主表"，但未提：业务子表序列化器（如 `ApiCollectionSerializer`）可能 **nested 显示原业务项目字段**（如 `project_type` 原在 `ApiProject`、现迁主表 `Project.project_type`），改 FK 指向后 nested 字段需同步改为主表字段；前端模板里 `item.project.xxx` 的取值也要改。建议步骤 4 显式加"检查并改写所有 nested 序列化器与前端模板中对旧业务项目字段的引用"。

### N5（低）历史业务项目 `owner` 非空假设
§5 `owner=mp.owner` 直接透传。若某历史业务项目 `owner` 为 NULL，赋给主表非空 `owner` 会报错。建议迁移前加校验 `SELECT COUNT(*) FROM *projects WHERE owner_id IS NULL`，或草图加 `owner=mp.owner or <兜底用户>`。

### N6（低）`filter().update()` 不触发信号
§5 用 `update()` 改 `project_id`，不触发 `MockRoute` 的 `post_save` 信号。若业务有依赖 save 信号的副作用（如刷新 mock 缓存、写审计），需手动补触发。建议在 §5 注释标注此行为。

### N7（低）工作量未按 N1 调整
若按 N1 把前端改造下沉各 Phase，Phase 1–4 各需加少量前端工作量（v3 §10 未单列）。可在 §10 注明"若前端随各 Phase 同步，Phase 1–4 各 +0.3~0.5 人日前端"。

---

## 四、修正清单（针对 v3，建议升 v4）

1. **N1（必改）**：前端项目页改造下沉各 Phase 同步进行（或 Phase 5 前置）；明确"每批后端路由变更与前端调用调整同批完成"，避免空窗。
2. N2：`created_at=mp.created_at or timezone.now()`，草图加 `import timezone`。
3. N3：§5 补 Api/Ui/App 批同构草图骨架 + 差异（无 key、用 `STATUS_MAP_API_UI_APP`、Ui 迁 `ui_base_url`）。
4. N4：各 Phase 步骤 4 加"改写 nested 序列化器与前端模板对旧业务项目字段的引用"。
5. N5：§9 加 `owner` 非空校验 SQL；草图加 `owner` 兜底。
6. N6：§5 注释标注 `update()` 不触发信号。
7. N7：§10 注明前端随批同步的工作量微调。

---

## 五、总体结论与下一步

**v3 已可视为"迁移机制正确、风险可控"的蓝本**，§5 草图重写后无逻辑 bug，v2 复审 11 项全部闭环。但 **N1「分批空窗」使"从 Phase 1 试点"在当前顺序下不成立**——必须先解决前后端同步问题，否则试点即破坏 app 前端项目页。

**建议**：升 v4（仅 N1 为实质改动，N2–N7 为草图/说明完善），按 N1 把前端改造随各 Phase 同步（或 Phase 5 前置），然后从 **Phase 0 + Phase 1（App，含 app 前端页同步改指主表）** 试点。

*复审 v3（2026-08-06），基于 v3 方案文档。三份文档（plan v3 + review v1 + review v2）均未执行/提交。*
