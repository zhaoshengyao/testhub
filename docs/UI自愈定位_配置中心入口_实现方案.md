# UI 自愈定位配置中心入口 — 实现方案

> 状态：待评审（未落地代码）
> 目标：把"自愈策略参数"从硬编码/运行时参数收口为配置中心可持久化配置，收口遗留项 ①（默认开/关）、②（开关落库）、④（超时/重试/退避旋钮）。
> 不在此方案：③ `call_ollama_api` 死代码清理（单独任务）；"自愈用哪个 LLM" 已由 `AIModelConfig` 角色回退链覆盖，不再加字段。

## 0. 设计原则

1. **复用现有模式**：对齐 `GenerationConfig`（Model + Serializer + `ModelViewSet` + `get_active_config()` + `IsAdminForWrite` + `/active` 端点 + 前端表单页）。注意：`GenerationConfig` 仅有 `get_active_config()`（无配置返回 None），本方案的 `get_effective()`（`get_active_config()` 返回 None 时回退内存默认，保证行为不变）是**新增**的安全回退层，非对齐全等。
2. **安全回退**：配置缺失（新库无 DB 行）时，`get_effective()` 返回一个内存默认对象，值与当前硬编码一致（`enable=True, max=3, timeout=120, retries=2, backoff=1`），保证行为不变、且自愈仍只在存在 LLM 配置时才真正生效（no-op 安全不变）。
3. **模型不落自愈细节**：每用例节流逻辑、LLM 角色回退链、定位器优先级均不动；本方案只把"可调参数"外置。

## 1. 后端 Model — `apps/requirement_analysis/models.py`

新增（对齐 `GenerationConfig` 风格）：

```python
class UiSelfHealConfig(models.Model):
    """UI 自愈定位全局配置（配置中心单例策略）"""
    name = models.CharField(max_length=100, default='默认自愈配置', verbose_name='配置名称')
    enable_self_heal = models.BooleanField(default=True, verbose_name='启用自愈定位',
                                          help_text='关闭后所有 UI 套件运行均不触发自愈重定位')
    max_self_heal_per_case = models.IntegerField(default=3, verbose_name='每用例自愈上限',
                                                help_text='单个用例内自愈重定位的最大次数（防掩盖真 bug）')
    llm_timeout = models.IntegerField(default=120, verbose_name='自愈 LLM 超时(秒)')
    llm_max_retries = models.IntegerField(default=2, verbose_name='自愈 LLM 最大重试',
                                          help_text='遇 429/超时/连接错误时的重试次数（不含首次）')
    llm_backoff_base = models.IntegerField(default=1, verbose_name='退避基数(秒)',
                                           help_text='指数退避基数：第 n 次重试等待 backoff_base * 2^(n-1) 秒')
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'ui_self_heal_config'
        verbose_name = 'UI 自愈定位配置'
        verbose_name_plural = 'UI 自愈定位配置'

    def __str__(self):
        return self.name

    @classmethod
    def get_active_config(cls):
        """返回 is_active=True 的行；无则 None。"""
        return cls.objects.filter(is_active=True).order_by('-updated_at').first()

    @classmethod
    def get_effective(cls):
        """返回生效配置；无 DB 行时返回内存默认（保证安全回退）。
        注：本方法是相对 GenerationConfig 新增的一层——GenerationConfig 仅有
        get_active_config（无配置返回 None），由调用方自行兜底；本方案把兜底内聚进
        get_effective，避免各消费点重复写默认字典。
        """
        cfg = cls.get_active_config()
        if cfg:
            return cfg
        return cls(name='默认自愈配置', enable_self_heal=True, max_self_heal_per_case=3,
                   llm_timeout=120, llm_max_retries=2, llm_backoff_base=1)
```

- `apps/requirement_analysis/admin.py`：注册 `UiSelfHealConfig` + `UiSelfHealConfigAdmin`（对齐 `GenerationConfigAdmin`）。

## 2. Serializer — `apps/requirement_analysis/serializers.py`

```python
class UiSelfHealConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = UiSelfHealConfig
        fields = ['id', 'name', 'enable_self_heal', 'max_self_heal_per_case',
                  'llm_timeout', 'llm_max_retries', 'llm_backoff_base',
                  'is_active', 'created_at', 'updated_at']
```

## 3. ViewSet — `apps/requirement_analysis/views.py`

```python
class UiSelfHealConfigViewSet(viewsets.ModelViewSet):
    """UI 自愈定位配置视图集（全局平台配置，写仅管理员，读允许已登录）"""
    queryset = UiSelfHealConfig.objects.all().order_by('-created_at')
    serializer_class = UiSelfHealConfigSerializer
    permission_classes = [IsAdminForWrite]
    # + @action(detail=False, methods=['get']) active  -> 返回 get_active_config()
    # + @action(detail=True, methods=['post']) enable -> 禁用其他后启用当前
    # 注意：非严格单例，允许多行；active 取 is_active=True 第一行，enable 会禁用其他所有。
    #       get_active_config 对齐 GenerationConfig（filter(is_active=True).first()），不带 order_by('-updated_at')。
```

## 4. URL 注册 — `apps/requirement_analysis/urls.py`

```python
router.register(r'ui-self-heal-config', UiSelfHealConfigViewSet, basename='uiselfhealconfig')
```

→ 端点：`/api/requirement-analysis/ui-self-heal-config/`（与 `generation-config` 同级）。

## 5. Migration

```bash
venv/Scripts/python.exe manage.py makemigrations requirement_analysis
```

生成 `00xx_ui_self_heal_config.py`。无需数据迁移（纯新增表）。

## 6. 前端路由 — `frontend/src/router/index.js`

在 `/configuration` 子路由 children 中加（侧栏由 `meta.title` 自动派生，无需改 `ConfigurationCenter.vue`）：

```js
{
  path: 'ui-self-heal',
  name: 'ConfigUiSelfHeal',
  component: () => import('@/views/configuration/UiSelfHealConfig.vue'),
  meta: { title: 'UI 自愈定位配置' }
}
```

## 7. 前端页面 — `frontend/src/views/configuration/UiSelfHealConfig.vue`

> **修订（审核 B1）**：原写"复用 `GenerationConfigView.vue`"，但 glob 证实该文件**不存在**。
> 配置中心真实只有 `ConfigurationCenter.vue` / `DifyConfig.vue` / `UIEnvironmentConfig.vue` / `AIIntelligentModeConfig.vue`。
> 改为**参照 `AIIntelligentModeConfig.vue`（已含"自愈复用"提示条）新建**表单页。

参照 `AIIntelligentModeConfig.vue` 新建，字段：
- 启用自愈（`el-switch`）
- 每用例自愈上限（`el-input-number`，1–10）
- 自愈 LLM 超时(秒)（`el-input-number`）
- 自愈 LLM 最大重试（`el-input-number`，0–5）
- 退避基数(秒)（`el-input-number`）
- 顶部沿用已有的"自愈复用 AI 探索测试配置"提示条（从 `AIIntelligentModeConfig.vue` 搬）
- 数据加载：`GET /active` 回填；保存：`POST` 新建或 `PUT /{id}` 更新

i18n：在 `locales/lang/{zh-cn,en}/configuration.js` 的 `aiMode` 旁新增 `uiSelfHeal` 一组（标题/各字段/保存/提示）。

## 8. 消费改造（核心接入）

### 8.1 `apps/ui_automation/self_heal.py`
- **import 位置（审核 F）**：`UiSelfHealConfig` 在 `apps/requirement_analysis/models.py`，须在**函数内部** `from apps.requirement_analysis.models import UiSelfHealConfig`（对齐 `selenium_engine._resolve_heal_config` 风格），避免模块加载期跨 app 循环依赖。
- 移除常量 `_SELF_HEAL_LLM_TIMEOUT = 120.0`，改为在函数内 `float(UiSelfHealConfig.get_effective().llm_timeout)`。
- `_call_llm_sync` 增加重试+指数退避：循环 `llm_max_retries + 1` 次；仅当异常属 **429 / timeout / 连接错误** 时重试（业务 4xx 如 401 不重试）；每次等待 `llm_backoff_base * 2**attempt` 秒。全部失败后返回 `None`（沿用现有降级语义）。

### 8.2 `apps/ui_automation/test_executor.py`
- **破坏性改动（审核 B2，必须）**：当前 `__init__` 默认 `enable_self_heal=True`、`max_self_heal=3`（**非 None**）。必须把默认改成 `None`，否则"未传入则读全局"分支永不触发、全局配置被架空。改后函数体：
  ```python
  if enable_self_heal is None:
      enable_self_heal = UiSelfHealConfig.get_effective().enable_self_heal
  if max_self_heal is None:
      max_self_heal = UiSelfHealConfig.get_effective().max_self_heal_per_case  # 审核 E：字段名映射
  ```
  `run_suite` 与运行弹窗仍可在调用时显式传入以覆盖全局。

### 8.3 `apps/ui_automation/selenium_engine.py`
- `__init__` 同 8.2：**同样必须把默认 `enable_self_heal=True`/`max_self_heal=3` 改为 `None`**（审核 B2），函数体补 None 分支读取 `get_effective()`（字段 `max_self_heal_per_case` → 实例 `max_self_heal`，审核 E），实时/探索路径同样收口。

### 8.4 `apps/ui_automation/views.py` `run_suite`（约 754 行）
- 改为：`global_cfg = UiSelfHealConfig.get_effective()`；`enable_self_heal = request.data.get('enable_self_heal', global_cfg.enable_self_heal)`；`max_self_heal = int(request.data.get('max_self_heal', global_cfg.max_self_heal_per_case) or 全局)`。

### 8.5 前端运行弹窗联动 `SuiteList.vue`
- **必须改 `data()` 初始值（审核 C）**：当前弹窗 `runConfig.enable_self_heal: true` 硬编码，会架空全局配置（即便后端 run_suite 读全局，前端总传 true，管理员关掉自愈也不生效）。改为：弹窗 `data()` 初始 `enable_self_heal` 设为 `null`，并在 `openRunDialog` 时 `GET /active` 回填；**处理 404 兜底（审核 D）**——无配置时 `/active` 返回 404（见真实 `views.py:1204`），前端用内存默认 `true`。自愈次数上限 `max_self_heal` 同步从全局 `max_self_heal_per_case` 回填。

## 9. 安全与回退（不变性保证）

- `get_effective()` 保证无 DB 行时返回内存默认 → 新库/未配置时行为=当前硬编码，零回归。
- 自愈仍受 LLM 角色回退链约束：只有存在 `ui_self_heal` 或 `browser_use_text` 模型配置时 `_can_self_heal` 才为真；否则即便全局"启用"也为 no-op（与现状一致）。
- 快照元素硬上限 60（`_SELF_HEAL_MAX_ELEMENTS`）**保持不变**——这是安全护栏，不暴露为配置。

## 10. 测试

- `apps/requirement_analysis/tests/test_models.py`：镜像 `GenerationConfigModelTest` 覆盖创建 / active 解析 / 默认回退。
- `apps/requirement_analysis/tests/test_views.py`：镜像 `GenerationConfigAPITest` 覆盖 CRUD + `/active` 端点（仅管理员可写）。
- `apps/ui_automation/tests_self_heal.py`：新增 mock `httpx.Client` 用例——验证 `_call_llm_sync` 重试+退避（首次 429→二次成功；超次数→返回 None）；验证 `_can_self_heal` 读取全局 `enable_self_heal` 标志。

## 11. 验证步骤

```bash
venv/Scripts/python.exe manage.py check
venv/Scripts/python.exe manage.py makemigrations requirement_analysis   # 生成迁移
venv/Scripts/python.exe manage.py migrate                              # 应用（开发库）
venv/Scripts/python.exe manage.py test apps.requirement_analysis apps.ui_automation --settings=backend.settings
cd frontend && NODE_OPTIONS=--max-old-space-size=12288 ./node_modules/.bin/vite build
venv/Scripts/python.exe scripts/smoke_test_self_heal.py                # 走全局配置真实 LLM
```

## 12. 涉及文件清单

新增：
- `apps/requirement_analysis/models.py`（UiSelfHealConfig）
- `apps/requirement_analysis/serializers.py`（UiSelfHealConfigSerializer）
- `apps/requirement_analysis/views.py`（UiSelfHealConfigViewSet）
- `apps/requirement_analysis/urls.py`（register）
- `apps/requirement_analysis/admin.py`（admin 注册）
- `apps/requirement_analysis/migrations/00xx_ui_self_heal_config.py`（自动生成）
- `frontend/src/views/configuration/UiSelfHealConfig.vue`（新建）
- `frontend/src/router/index.js`（子路由）
- `frontend/src/locales/lang/{zh-cn,en}/configuration.js`（i18n）

修改：
- `apps/ui_automation/self_heal.py`（超时读数 + 重试退避）
- `apps/ui_automation/test_executor.py`（默认参数读全局配置）
- `apps/ui_automation/selenium_engine.py`（默认参数读全局配置）
- `apps/ui_automation/views.py`（run_suite 默认读全局配置）
- `frontend/src/views/ui-automation/suites/SuiteList.vue`（弹窗默认读全局开关）

## 13. 明确不做（Out of Scope）

- **③ `call_ollama_api` 死代码清理**：本方案不动；作为独立小任务决定"删除"或"接线复用"。
- **快照上限 60 外置**：保持硬编码常量（安全护栏）。
- **自愈改为默认关闭**：本方案默认 `enable_self_heal=True`（与现状一致）；如需默认关闭，在配置中心把该开关关掉即可，无需改代码。
