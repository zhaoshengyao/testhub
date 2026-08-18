# 方案 B 复审报告（v2 审查）

> 审查对象：`docs/plan_project_unification_b.md`（2026-08-06 v2 版）
> 审查方式：对照 v1 审核报告 11 项修正闭环 + 独立复审（含对主表 `projects.models` 与全工程 `ForeignKey(Project)` 引用的实地核实）
> 审查结论：**v2 已闭环 v1 全部 11 项修正，质量显著优于 v1；但复审新发现 2 个高优先级草图缺陷 + 5 个中优先级 + 4 个低优先级，其中 2 个高为数据迁移草图的实际缺陷，动手前必须修。**

---

## 一、v1 的 11 项修正闭环确认（均已落实）

| # | 修正项 | v2 落点 | 状态 |
|---|---|---|---|
| ① | 删除 `MockProjectProfile` 折中思路 | §1.1 第 67 行明确"主表全吸收" | ✅ |
| ② | 主表字段加 help_text + `generate_project_key` | §1.1 第 59-88 行 | ✅ |
| ③ | Mock status 字面量 `'ACTIVE'`→`'active'` | §2.1 第 108-111 行 ⚠️ 警告 | ✅ |
| ④ | 每批补充 `related_name` 全局唯一清单 | §4 各 Phase（app_/api_/ui_/mock_ 前缀） | ✅ |
| ⑤ | 每批补充全局 grep 模型类名替换 | §3 步骤 2、§4 各 Phase | ✅ |
| ⑥ | Phase 4 拆 data+delete 两批 + 前端 Mock 下拉 | §4 Phase 4（4a/4b） | ✅ |
| ⑦ | Phase 5 序列化器接受 category + Ui base_url 必填 | §4 Phase 5 第 219-220 行 | ✅ |
| ⑧ | §5 reverse 明确仅开发期、生产走备份 | §5 第 281-297 行注释 | ✅ |
| ⑨ | §6 回滚预案重写（全量备份恢复） | §6 第 301-312 行 | ✅ |
| ⑩ | §7 风险表新增 3 行 | §7 第 320-325 行 | ✅ |
| ⑪ | §9 前置检查加 grep + 大表 COUNT | §9 第 348-367 行 | ✅ |

**结论：v1 审核提出的阻断性与高优先级缺陷在 v2 中已全部消除，方案已具备可执行骨架。**

---

## 二、复审新发现（v2 仍存在的问题）

### 🔴 高优先级（数据迁移草图的实际缺陷，动手必踩）

#### RH1. 数据迁移机制自相矛盾 + 大表不可扩展
- **矛盾点**：§2.3 写明"数据迁移用 `bulk_create(..., batch_size=500)` 显式传入原 created_at"，但 §5 草图（第 257-279 行）用的是逐条 `Project.objects.create()`；两处口径不一。
- **大表致命点**：§5 草图把全部 `id_map` 载入内存，再对每条 `MockRoute`/`MockLog` 调 `.save(update_fields=['project_id'])` 逐条写。而 §9 已明确标注 `mock_logs`、`ui_test_case_executions` 为**大表**——百万级行时：① 内存 `id_map` + `filter(project_id__in=id_map)` 直接 OOM；② 逐条 `save` 极慢且触发信号/校验。
- **修正**：统一为"按 `id_map` 遍历、按旧 `project_id` 直接 `UPDATE`"模式；主项目创建走 `create`（触发 `save()` 生成 key、显式传 `created_at`），不用 `bulk_create`（bulk_create 绕过 `save()` 不生成 key）。修补草图见第四节。

#### RH2. 迁移草图未处理 `MockProject.project_key` 为空
- `MockProject.project_key` 定义是 `null=True, blank=True`（可空）。若历史库存在 `project_key` 为空的 Mock 项目（创建时未触发 save 或脏数据），§5 草图 `project_key=mp.project_key` 会把空值原样搬入主表 → 该 Mock 的 `/mock/<key>/` 外链 404，违反方案"URL 契约不变"核心目标。
- **修正**：草图中 `project_key` 取 `mp.project_key or 生成的唯一 key`，且需校验唯一性（复用主表 `generate_project_key` 思路）。

### 🟡 中优先级

#### RM1. §4 缺"主表现有 related_name 已核对"说明
- 经实地核实，主表现有 `related_name` 为 `testcases`/`reports`/`environments`/`test_runs`/`requirement_documents`/`owned_projects`(User侧)/`joined_projects`(User侧) 等；v2 新加的 `app_/api_/ui_/mock_` 前缀相关名与现有**全部不冲突**（已确认安全）。但文档未写明此核对动作，建议各 Phase 补一句"已比对主表现有 related_name 无冲突"，避免后续维护者疑虑。

#### RM2. §8.3 验证口径错误
- 原文"`COUNT(projects)` 增量 == 各旧表 COUNT(*) 之和"会把**原有 core 项目**也算进主表增量，导致计数永远对不上。
- **修正**：改为"主表 `category IN ('api','ui','app','mock')` 的 COUNT == 旧 4 表 COUNT(*) 之和"。

#### RM3. §4 Phase 2 缺 `project_type` 过滤逻辑改造
- ApiCollection/Environment 等若按原 `ApiProject.project_type` 过滤，合并后须改查主表 `project_type`；文档只说"保留 project_type 落到主表"，未提"按 project_type 过滤的业务代码同步改查主表"。属 grep 替换的遗漏点。

#### RM4. §2.2 角色体系统一说明缺失
- `ProjectMember.role` 已核实有 `unique_together=['project','user']`（兜底成立 ✅）。但方案应明确："合并后所有业务类型成员共享同一 `ProjectMember` 表，角色统一为 owner/admin/developer/tester/viewer；原业务项目裸成员统一映射 `tester`，owner 映射 `owner`"。属说明完善，避免前端成员管理改造时歧义。

#### RM5. 统一后"项目下拉混杂多 category"未处理（继承 v1 L2）
- 合并后 pipeline、AI 用例生成等选择器 `getProjects()` 会列出所有 category 项目；应在相关选择器按业务需要过滤 `category`（如 AI 流水线只列 `category='core'` 或特定类型），否则用户会看到无关项目。建议补到 Phase 5。

### 🟢 低优先级 / 完善

- **RL1**：§9 前置检查应补两条"双保险"——① 确认主表 `created_at` 非 `auto_now_add`（已核实=`default=timezone.now`，成立）；② 确认 `ProjectMember` 有 `unique_together`（已核实存在，成立）。虽已成立，列为动手前确认项更稳妥。
- **RL2**：§6/§9"增量备份"措辞不准——`mysqldump` 是逻辑**全量**备份，应改为"每批全量备份"。
- **RL3**：§1.1 应说明"Phase 0 `ADD COLUMN category DEFAULT 'core'` 后，MySQL 自动回填现有主项目=core，无需单独数据迁移"。
- **RL4**：§5 草图 `STATUS_MAP` 仅给 Mock；Api/Ui/App 映射只在 §2.1 表格，建议草图补全或注明"同构字典见 §2.1"。

---

## 三、经核实已排除的原担心点（明确告知，无需再处理）

| 担心项 | 核实结果 | 结论 |
|---|---|---|
| 主表 `created_at` 是否 `auto_now_add`（会致 §2.3 失效） | `created_at = DateTimeField(default=timezone.now)` 非 auto_now | ✅ 排除，保时间方案成立 |
| `ProjectMember.unique_together` 是否存在（§2.2 兜底） | `unique_together = ['project','user']` 存在 | ✅ 排除 |
| 主表 `owner` 字段名/类型是否匹配 | 字段名 `owner`，`FK(User)` | ✅ 排除 |
| 新加 `related_name` 是否与主表现有冲突 | 新加均带类型前缀，与现有无重叠 | ✅ 排除 |

> 上述 4 项在 v1 审核中未被点名，但属方案成立前提；本次复审已实地核实，均安全。

---

## 四、高优先级缺陷修补草图（RH1 + RH2）

替换 §5 草图第 248-279 行的数据迁移核心逻辑：

```python
import uuid
from django.db import migrations

STATUS_MAP = {'ACTIVE': 'active', 'INACTIVE': 'paused'}

def _gen_key(Project, used_keys):
    """保证唯一（覆盖 mp.project_key 为空的情形）"""
    while True:
        k = uuid.uuid4().hex[:12]
        if k not in used_keys and not Project.objects.filter(project_key=k).exists():
            used_keys.add(k)
            return k

def forwards(apps, schema_editor):
    MockProject   = apps.get_model('mock_server', 'MockProject')
    Project       = apps.get_model('projects', 'Project')
    ProjectMember = apps.get_model('projects', 'ProjectMember')
    MockRoute     = apps.get_model('mock_server', 'MockRoute')
    MockLog       = apps.get_model('mock_server', 'MockLog')

    used_keys = set(Project.objects.values_list('project_key', flat=True))
    id_map = {}
    for mp in MockProject.objects.all():
        # RH2：project_key 为空则生成唯一 key，保 URL 契约
        key = mp.project_key or _gen_key(Project, used_keys)
        new_p = Project.objects.create(   # RH1：用 create 触发 save()、显式传 created_at
            name=mp.name, description=mp.description,
            status=STATUS_MAP.get(mp.status, 'active'),
            owner=mp.owner, category='mock',
            project_key=key, mock_base_url=mp.base_url,
            cors_enabled=mp.cors_enabled, is_public=mp.is_public,
            created_at=mp.created_at,
        )
        ProjectMember.objects.create(project=new_p, user=mp.owner, role='owner')
        for u in mp.members.all():
            if u.id != mp.owner_id:
                ProjectMember.objects.get_or_create(project=new_p, user=u, defaults={'role': 'tester'})

    # RH1：不载入内存 id_map，按旧 project_id 直接 UPDATE（大表安全）
    for old_id, new_id in id_map.items():
        MockRoute.objects.filter(project_id=old_id).update(project_id=new_id)
        MockLog.objects.filter(project_id=old_id).update(project_id=new_id)
```

> 其他批次（App/Api/Ui）的 `id_map` 改写同理改用"按 old_id 遍历 UPDATE"，不要 `filter(project_id__in=id_map)` + 逐条 `save`。

---

## 五、针对 v2 的修正清单（建议改动）

1. **§5 草图**：按第四节修补——统一用 `create`、按 old_id 遍历 `update`、project_key 空值生成。（解决 RH1/RH2）
2. **§2.3**：删除"`bulk_create`"表述，改为"数据迁移主项目用 `Project.objects.create()` 逐条（触发 save 生成 key）"。（解决 RH1 矛盾）
3. **§8.3**：验证口径改为"主表 `category IN ('api','ui','app','mock')` 的 COUNT == 旧 4 表之和"。（RM2）
4. **§4 各 Phase**：补"已比对主表现有 related_name 无冲突"一句。（RM1）
5. **§4 Phase 2**：补充"按 `project_type` 过滤的业务代码同步改查主表"。（RM3）
6. **§2.2**：补角色体系统一说明（所有业务类型成员共享 ProjectMember，role 统一 5 值）。（RM4）
7. **§4 Phase 5**：补充"相关选择器按业务过滤 category，避免下拉混杂"。（RM5，继承 L2）
8. **§9 前置检查**：加"确认 `created_at` 非 auto_now_add""确认 `ProjectMember.unique_together` 存在"两项。（RL1）
9. **§6/§9**："增量备份"→"每批全量备份"。（RL2）
10. **§1.1**：补"现有主项目 ADD COLUMN 后自动标记 core，无需迁移"。（RL3）
11. **§5 草图**：Api/Ui/App 的 STATUS_MAP 补全或注明"见 §2.1"。（RL4）

---

## 六、总体结论与下一步

- v2 已**消除 v1 全部阻断/高危缺陷**，结构完整、路线清晰，可作为实施蓝本。
- 复审再发现的 **2 个高优先级均为数据迁移草图级缺陷**（大表改写机制 + project_key 空值），不影响架构决策，但**动手写实际 migration 前必须按第四节修补**，否则 Phase 3/4 必遇 OOM 或 Mock 外链失效。
- 5 个中优先级（验证口径、过滤改造、说明完善）建议在写代码时一并纳入。
- **建议下一步**：先按本复审 11 项修正把 `plan_project_unification_b.md` 升到 v3（主要是 §5 草图 + §2.3 + §8.3 三处实质改动，其余为说明完善），然后从 **Phase 0 + Phase 1（App）** 试点——App 批最简单（4 引用、无独有强约束、related_name 冲突最少），可最早验证"按 old_id UPDATE 改写"与"全局 grep 替换"两机制是否跑通，再推广至 Api/Ui/Mock。

*复审报告 v2（2026-08-06），基于 v2 方案实地核实主表模型与全工程 ForeignKey 引用后独立出具。未执行任何代码/迁移/提交。*
