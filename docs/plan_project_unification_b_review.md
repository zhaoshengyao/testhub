# 方案 B 审核报告

> 审核对象：`docs/plan_project_unification_b.md`（2026-08-05 版）
> 审核结论：**方向正确、结构完整，但存在 2 个阻断性问题 + 4 个高优先级缺陷 + 7 个中优先级缺陷，当前版本不可直接执行，需修订后进入 Phase 0。**

---

## 一、阻断性问题（必须修，否则 migrate 失败或不可回滚）

### B1. `related_name` 全局冲突 → migrate 必失败
业务子表合并到主 `Project` 后，多个模型对主表使用了相同的 `related_name`，Django 会报 *reverse accessor clashes*：

| 冲突字段 | Ui 项目 | App 项目 | 结果 |
|---|---|---|---|
| `test_suites` | `UiProject.TestSuite` | `AppProject.AppTestSuite` | **冲突** |
| `elements` | `UiProject.Element` | `AppProject.AppElement` | **冲突** |
| `test_cases` | `UiProject.TestCase` | `AppProject.AppTestCase` | **冲突**（主表既有 `TestCase` 用 `testcases`，拼写不同暂避，但 Ui/App 之间冲突） |

修正：为每个业务子表规划**全局唯一**的 `related_name`（如 `ui_test_suites`/`app_test_suites`、`ui_elements`/`app_elements`、`ui_test_cases`/`app_test_cases`）。共涉及 12+4+3+2 处引用需逐一核对，且 `UiScheduledTask` 原无 `related_name` 也需补。

### B2. 回滚预案不可执行（`reverse_code` 不完整）
方案 §6 声称"每批 data migration 带 `reverse_code`，失败执行 `migrate <app> <上一批>` 即可回退"。但：
- schema 迁移已将业务子表外键从 `ApiProject` 改为 `Project`；data 迁移又把 `MockRoute.project_id` 改写为新主项目 id。
- 文档草图的 `reverse` 仅 `Project.objects.filter(category='mock').delete()`，**未把业务子表 `project_id` 改回旧表 id**。
- reverse 执行时已无法取得 forwards 构建的 `id_map`（旧 id↔新 id 映射），无法复原。

结论：外键改指向后，"单批 `migrate` 回滚"在技术上不可靠。
修订：明确 `reverse_code` **仅用于开发期演练**；生产回滚一律走 Phase 0 全量 `mysqldump` 恢复。若想保留反向能力，reverse 须借助"旧表仍在的过渡期"用 `name+owner` 重匹配业务子表（脆弱，仅兜底）。

---

## 二、高优先级缺陷

### H1. Mock `project_key` 自动生成逻辑未迁移
原 `MockProject.generate_project_key()` 在 `save()` 时保证唯一。合并后 `project_key` 在主 `Project` 上，但：
- 主 `Project` 没有 `generate_project_key()` 方法；新建 `category='mock'` 项目时不会自动生成 key。
- 唯一性检查 `MockProject.objects.filter(project_key=key).exists()` 需改为 `Project.objects.filter(project_key=key).exists()`。

修正：在主 `Project` 增加 `generate_project_key()`（或抽到创建服务），并在 `save()` 中对 `category='mock' and not project_key` 自动生成。

### H2. Mock `status` 校验迁移后语义需改写（文档遗漏）
`engine.handle_mock_request` 现有 `if project.status != 'ACTIVE': return 403`。合并后主表 status 用 `active/paused/...`，映射 `INACTIVE→paused`。校验须改为 `if project.status != 'active': 403`。方案 §4 提到改查主表，但**未明确把 `'ACTIVE'` 字面量改为 `'active'`**，极易遗漏导致所有 Mock 返回 403。

### H3. `is_public`/`cors_enabled` 混入核心表 + 安全语义
主 `Project` 被 11 个核心模型引用，给它加 `is_public`(默认 True) 是设计异味：新建任何主项目默认"公开"。虽仅 mock 逻辑读取，但需在字段 `help_text` 明确"**仅在 `category='mock'` 时有意义**"，避免未来误用做核心项目鉴权。

### H4. 方案定义不纯（混入方案 C 思路）
§1.1 末尾"若嫌主表膨胀，可抽 `MockProjectProfile` 1:1 表"本质是方案 C 的折中，与"删 4 表、彻底统一"的方案 B 定义冲突，误导读者。建议：本期明确"主表全吸收"，删除该可选优化段（或单列"后续可选优化"并标注不在本期）。

---

## 三、中优先级缺陷

### M1. `category` 写入时机与序列化器
- 数据迁移给旧项目打 `category`，但**新建项目**时 `category` 由谁设？统一页创建需按所选类型赋值，主 `Project` 序列化器须接受 `category` 字段。方案 Phase 5 未提序列化器改动。

### M2. Ui `base_url` 必填校验需保留
原 `UiProject.base_url` 必填；合并后主表 `ui_base_url` 可空。前端统一页对 `category='ui'` 必须保持 `base_url` 必填校验，否则数据不一致。方案未提。

### M3. 前端 Mock 页 project 下拉数据源
`MockRoute`/`MockLog` 创建时项目下拉来自 Mock 项目。合并后该下拉须查主表 `category='mock'`。方案 §4 提到"业务改查主项目"但前端下拉改造细节缺失。

### M4. 不止模型 FK：全局 grep 替换模型类引用
Explore 调研聚焦 FK 引用，但 `views.py`/`serializers.py`/`permissions.py`/`utils.py` 里 `from apps.api_testing.models import ApiProject` 等**直接 import** 也要改。方案 §4 列了文件但未强调"全量 `grep -rn "ApiProject\|UiProject\|AppProject\|MockProject" apps/` 替换"，遗漏会导致 ImportError/运行时错误。

### M5. Phase 4 拆两批更安全
Mock 的 data migration（读旧 `MockProject`）与 `DeleteModel(MockProject)` 建议拆成两个 migration：先 data（旧表仍在），后 delete 模型，避免同批 state 演进导致 historical model 读取异常。

### M6. DROP 旧表窗口
Phase 6 DROP 后不可 reverse，依赖全量备份。应在确认稳定后**单独发布窗口**执行，且 DROP 前再次 `mysqldump`。

### M7. 大表锁表
`MockLog`、`UiTestCaseExecution` 等可能数据量大。`ALTER TABLE` 改外键 + 批量 `UPDATE project_id` 在 MySQL 会锁表/主从延迟。建议：评估行数后，大表用在线 DDL（gh-ost/pt-osc）或业务低峰窗口，或按主键切片分批 UPDATE。

---

## 四、低优先级 / 建议

- **L1**：三层 `base_url`（`ProjectEnvironment` / `ui_base_url` / `mock_base_url`）概念重叠，建议在统一页 UI 上区分"环境地址 / UI 默认地址 / Mock 转发地址"。
- **L2**：主项目下拉将混杂多 `category`（pipeline、AI 用例生成等选 project 时会列出所有类型）。建议这些选择器按业务需要过滤 `category`。
- **L3**：Phase 5 前端合并估 3 人日偏乐观（5 页差异大、动态字段多），建议 5+。
- **L4**：status 映射信息无损，但前端核心项目列表展示 mock 项目时 status 标签需适配（`active` 同时代表"进行中"和"Mock 启用"）。

---

## 五、修正清单（建议对方案文档做的改动）

1. §1.1 删除 `MockProjectProfile` 折中段（或标注"不在本期"）。
2. §1.1 给 `is_public`/`cors_enabled`/`project_key` 加 `help_text` 说明"仅 `category='mock'` 有效"；补充主 `Project.generate_project_key()`。
3. §2.1 补充 Mock status 校验字面量 `'ACTIVE'`→`'active'` 改写项。
4. §4 每批补充 `related_name` 去重清单（全局唯一）。
5. §4 每批补充"全局 grep 模型类名替换"步骤（views/serializers/permissions/utils）。
6. §4 Phase 4 拆 data + delete 两批；补充前端 Mock 下拉改查 `category='mock'`。
7. §4 Phase 5 补充主 `Project` 序列化器接受 `category`；Ui `base_url` 必填校验；工作量上调。
8. §5 迁移草图 reverse 补全（业务子表 `project_id` 复原）或将回滚策略改为"仅全量备份恢复"并在文档明确。
9. §6 回滚预案改为：reverse_code 仅开发期；生产回滚=全量 `mysqldump` 恢复；Phase 6 DROP 单列发布窗口+二次备份。
10. §7 风险表新增"related_name 冲突(migrate 失败)""Mock status 字面量遗漏(全 403)""大表锁表"。
11. §9 前置检查增加模型类名引用统计 + 大表 `COUNT`。

---

## 六、总体建议

方案 B 技术路线可行，但当前稿在**数据库迁移安全性（related_name 冲突、回滚不可执行）** 与 **Mock 契约保真（project_key 生成、status 字面量）** 两处有实质性缺口。建议修订上述 11 项后，从 **Phase 0 + Phase 1（App）** 试点：App 批最简单（4 引用、无独有强约束、related_name 冲突最少），可最早暴露 `related_name` / 回滚 / 全局 grep 三套机制是否跑通，再推广到 Api / Ui / Mock。
