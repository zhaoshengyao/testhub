<template>
  <div class="scenario-editor">
    <div class="page-header">
      <el-button text @click="goBack">
        <el-icon><ArrowLeft /></el-icon>
        返回
      </el-button>
      <h2 class="page-title">{{ isEdit ? '编辑压测场景' : '新建压测场景' }}</h2>
    </div>

    <el-card class="form-card" shadow="never">
      <el-form :model="form" label-width="110px" style="max-width: 1000px">
        <el-form-item label="所属项目" required>
          <el-select
            v-model="form.project"
            placeholder="选择项目"
            filterable
            style="width: 100%"
            @change="onProjectChange"
          >
            <ProjectOptions :projects="projectList" />
          </el-select>
        </el-form-item>
        <el-form-item label="场景名称" required>
          <el-input v-model="form.name" placeholder="如：首页接口压测" maxlength="200" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input
            v-model="form.description"
            type="textarea"
            :rows="2"
            placeholder="场景说明（可选）"
          />
        </el-form-item>
        <el-form-item label="模式">
          <el-radio-group v-model="form.mode">
            <el-radio-button value="form">表单模式</el-radio-button>
            <el-radio-button value="script">脚本模式</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <!-- 表单模式：从项目接口列表选接口 + 权重 -->
        <template v-if="form.mode === 'form'">
          <el-form-item label="选择接口" required>
            <el-select
              v-model="selectedIds"
              multiple
              filterable
              collapse-tags
              collapse-tags-tooltip
              :loading="requestsLoading"
              :disabled="!form.project"
              :placeholder="form.project ? '从本项目接口列表中选择要压测的接口' : '请先选择所属项目'"
              style="width: 100%"
              @change="onSelectedChange"
            >
              <el-option
                v-for="r in selectableRequests"
                :key="r.id"
                :label="`${r.method} ${r.name}`"
                :value="r.id"
              >
                <span class="opt-method">{{ r.method }}</span>
                <span>{{ r.name }}</span>
                <span class="opt-url">{{ r.url }}</span>
              </el-option>
            </el-select>
            <div class="task-hint">
              接口来自「接口测试 → 接口管理」，压测侧<strong>不新建接口</strong>；
              请求方法、路径、请求头、参数、请求体、断言全部按接口定义自动带入。
              <span v-if="form.project && !requestsLoading && !requests.length">
                该项目下暂无接口，请先到「接口测试 → 接口管理」创建。
              </span>
            </div>
          </el-form-item>

          <el-form-item label="接口序列">
            <div class="task-editor">
              <el-table
                v-if="previewTasks.length"
                :data="previewTasks"
                size="small"
                border
                style="width: 100%"
              >
                <el-table-column label="方法" width="90">
                  <template #default="{ row }">
                    <el-tag size="small" effect="plain">{{ row.method }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="接口" min-width="180">
                  <template #default="{ row }">
                    <div>{{ row.name }}</div>
                    <div class="cell-sub">{{ row.collection_name || '-' }}</div>
                  </template>
                </el-table-column>
                <el-table-column label="压测路径" min-width="220">
                  <template #default="{ row }">
                    <div><code>{{ row.path }}</code></div>
                    <div v-if="queryPreview(row)" class="cell-sub">query: {{ queryPreview(row) }}</div>
                  </template>
                </el-table-column>
                <el-table-column label="请求细节" min-width="170">
                  <template #default="{ row }">
                    <div class="cell-sub">请求头 {{ headerCount(row) }} 项</div>
                    <div class="cell-sub">{{ bodyLabel(row) }}</div>
                    <div v-if="row.assertions?.length" class="cell-sub">
                      断言 {{ row.assertions.length }} 条
                    </div>
                  </template>
                </el-table-column>
                <el-table-column label="权重" width="130">
                  <template #default="{ row }">
                    <el-input-number
                      v-model="row.weight"
                      :min="1"
                      :max="100"
                      size="small"
                      @change="onWeightChange(row)"
                    />
                  </template>
                </el-table-column>
                <el-table-column label="操作" width="70" align="center">
                  <template #default="{ row }">
                    <el-button type="danger" text @click="removeSelected(row.request_id)">
                      <el-icon><Delete /></el-icon>
                    </el-button>
                  </template>
                </el-table-column>
              </el-table>

              <el-alert
                v-else-if="!selectedIds.length"
                type="info"
                :closable="false"
                show-icon
                title="尚未选择接口"
                description="上方选择接口后，这里会显示将要压测的请求（方法、路径、请求头、请求体、断言）。"
              />

              <div class="task-hint">
                权重越大的接口被压测频率越高（权重即 locust 的 <code>@task(N)</code>）。
                压测路径取自接口 URL 的<strong>路径部分</strong>，host 由执行时选择的环境决定 ——
                这样同一场景可以压测试环境或预发环境，不受接口里写死的地址限制。
                <br />
                本场景只记录"压哪些接口"（<code>request_id</code> + 权重），
                <strong>每次执行都会重新读取接口的最新定义</strong> ——
                在「接口管理」里改了接口，这里直接生效，无需回场景重存。
              </div>
            </div>
          </el-form-item>

          <el-form-item v-if="previewError">
            <el-alert type="error" :closable="false" show-icon :title="previewError" />
          </el-form-item>

          <el-form-item label="能力边界">
            <div class="scope-note">
              <div>· 请求头 / 参数 / 请求体 / 接口自带断言：已支持（按接口定义自动带入）。</div>
              <div>· 登录态：接口配置的 bearer / basic / apikey 已支持；其他鉴权类型会被拒绝。</div>
              <div>
                · 变量占位：<code>{{ varSyntax }}</code> 取自目标环境的环境变量与项目全局变量；
                <code>{{ fnSyntax }}</code> 走数据工厂。
              </div>
              <div class="scope-unsupported">
                · 暂不支持：提取器（跨请求传值）、form-data / binary 请求体、接口前置/后置脚本、
                json_schema 断言 —— 选中此类接口会在这里直接报错并说明原因，不会静默降级。
              </div>
              <div class="scope-unsupported">
                · 接口被删除 / 移出本项目 / 后来新增了上面这些能力时，
                <strong>执行会在发起前被拦下</strong>并提示具体是哪个接口、哪一项，
                不会拿旧数据照跑。
              </div>
            </div>
          </el-form-item>
        </template>

        <!-- 脚本模式：locustfile 源码 -->
        <template v-else>
          <el-form-item label="Locustfile">
            <el-input
              v-model="form.locustfile"
              type="textarea"
              :rows="16"
              class="code-editor"
              placeholder="粘贴或编写 locustfile.py 源码（HttpUser + @task）"
            />
            <div class="task-hint">脚本模式直接使用你提供的 locustfile，需定义 HttpUser 及其 host</div>
          </el-form-item>
        </template>

        <el-divider content-position="left">默认执行参数</el-divider>
        <el-form-item label="并发用户数">
          <el-input-number v-model="form.default_users" :min="1" :max="10000" />
        </el-form-item>
        <el-form-item label="每秒启动">
          <el-input-number v-model="form.default_spawn_rate" :min="1" :max="1000" />
        </el-form-item>
        <el-form-item label="默认时长">
          <el-input v-model="form.default_run_time" placeholder="如 30s / 1m / 5m" style="width: 200px" />
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :loading="saving" @click="handleSave">保存</el-button>
          <el-button @click="goBack">取消</el-button>
        </el-form-item>
      </el-form>
    </el-card>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ArrowLeft, Delete } from '@element-plus/icons-vue'
import {
  getScenario,
  createScenario,
  updateScenario,
  previewScenarioTasks,
  getProjectApiRequests
} from '@/api/perfTesting'
import { getProjects } from '@/api/projects'
import ProjectOptions from '@/components/ProjectOptions.vue'

const route = useRoute()
const router = useRouter()

const isEdit = computed(() => !!route.params.id)

// 模板里不能直接写 {{变量}}（会与 Vue 插值冲突），放到脚本里
const varSyntax = '{{变量名}}'
const fnSyntax = '${函数()}'

const projectList = ref([])
const saving = ref(false)

// 项目接口列表（压测的唯一接口来源）
const requests = ref([])
const requestsLoading = ref(false)

// 已选接口（只保存 request_id + weight，其余由服务端按接口定义重建）
const selected = ref([])
const selectedIds = computed({
  get: () => selected.value.map((t) => t.request_id),
  set: (ids) => {
    const weights = new Map(selected.value.map((t) => [t.request_id, t.weight]))
    selected.value = ids.map((id) => ({ request_id: id, weight: weights.get(id) || 1 }))
  }
})

// 服务端解析出的"将压测的请求"（含能力边界判定）
const previewTasks = ref([])
const previewError = ref('')
let previewTimer = null

const emptyForm = () => ({
  project: null,
  name: '',
  description: '',
  mode: 'form',
  locustfile: '',
  default_users: 10,
  default_spawn_rate: 1,
  default_run_time: '1m'
})

const form = ref(emptyForm())

const selectableRequests = computed(() => {
  const chosen = new Set(selected.value.map((t) => t.request_id))
  return requests.value.filter((r) => !chosen.has(r.id))
})

const headerCount = (row) => Object.keys(row.headers || {}).length
const queryPreview = (row) => {
  const keys = Object.keys(row.query || {})
  return keys.length ? keys.join(', ') : ''
}
const bodyLabel = (row) => {
  const kind = row.body?.kind
  if (!kind || kind === 'none') return '无请求体'
  return { json: '请求体：JSON', form: '请求体：form-urlencoded', raw: '请求体：原始文本' }[kind] || kind
}

const loadProjectRequests = async () => {
  requests.value = []
  previewTasks.value = []
  if (!form.value.project) return
  requestsLoading.value = true
  try {
    const { data } = await getProjectApiRequests(form.value.project)
    requests.value = data.results || data || []
  } catch (e) {
    console.error(e)
    requests.value = []
    ElMessage.error('加载项目接口列表失败')
  } finally {
    requestsLoading.value = false
  }
}

const onProjectChange = () => {
  // 换项目 → 已选接口与预览都必须清空（旧接口不属于新项目）
  selected.value = []
  previewTasks.value = []
  previewError.value = ''
  loadProjectRequests()
}

const onSelectedChange = () => {
  selected.value = selected.value.map((t) => ({ request_id: t.request_id, weight: t.weight || 1 }))
  schedulePreview()
}

const onWeightChange = (row) => {
  const target = selected.value.find((t) => t.request_id === row.request_id)
  if (target) target.weight = row.weight
}

const removeSelected = (requestId) => {
  selected.value = selected.value.filter((t) => t.request_id !== requestId)
  schedulePreview()
}

// 预览由**服务端**解析：前端不重复实现"接口是否可用/路径怎么取"的判断
const schedulePreview = () => {
  if (previewTimer) clearTimeout(previewTimer)
  previewTimer = setTimeout(fetchPreview, 250)
}

const fetchPreview = async () => {
  previewError.value = ''
  if (!form.value.project || !selected.value.length) {
    previewTasks.value = []
    return
  }
  try {
    const { data } = await previewScenarioTasks({
      project: form.value.project,
      tasks: selected.value.map((t) => ({ request_id: t.request_id, weight: t.weight }))
    })
    previewTasks.value = (data.tasks || []).map((t) => ({
      ...t,
      weight: t.weight || 1
    }))
  } catch (error) {
    previewTasks.value = []
    previewError.value =
      error.response?.data?.detail || error.message || '解析所选接口失败'
  }
}

const goBack = () => {
  router.push('/perf-testing/scenarios')
}

const buildPayload = () => {
  const payload = {
    project: form.value.project,
    name: form.value.name,
    description: form.value.description,
    mode: form.value.mode,
    default_users: form.value.default_users,
    default_spawn_rate: form.value.default_spawn_rate,
    default_run_time: form.value.default_run_time
  }
  if (form.value.mode === 'script') {
    payload.locustfile = form.value.locustfile
    payload.form_config = {}
  } else {
    payload.locustfile = ''
    // 只提交 request_id + weight；method/path/头/体/断言由服务端从接口库重建
    payload.form_config = {
      tasks: selected.value.map((t) => ({ request_id: t.request_id, weight: t.weight || 1 }))
    }
  }
  return payload
}

const validate = () => {
  if (!form.value.project) {
    ElMessage.warning('请选择所属项目')
    return false
  }
  if (!form.value.name.trim()) {
    ElMessage.warning('请输入场景名称')
    return false
  }
  if (form.value.mode === 'form') {
    if (!selected.value.length) {
      ElMessage.warning('请至少选择一个接口（压测不新建接口，需从项目接口列表中选择）')
      return false
    }
    if (previewError.value) {
      ElMessage.warning('所选接口存在不支持的能力，请先处理：' + previewError.value)
      return false
    }
  } else if (!form.value.locustfile.trim()) {
    ElMessage.warning('脚本模式需填写 locustfile 源码')
    return false
  }
  return true
}

const handleSave = async () => {
  if (!validate()) return
  saving.value = true
  try {
    const payload = buildPayload()
    if (isEdit.value) {
      await updateScenario(route.params.id, payload)
      ElMessage.success('已保存')
    } else {
      await createScenario(payload)
      ElMessage.success('已创建')
    }
    router.push('/perf-testing/scenarios')
  } catch (error) {
    const detail = error.response?.data
    let msg = error.message || '未知错误'
    if (detail && typeof detail === 'object') {
      const first = Object.values(detail)[0]
      msg = Array.isArray(first) ? first[0] : JSON.stringify(detail)
    }
    ElMessage.error('保存失败: ' + msg)
  } finally {
    saving.value = false
  }
}

const loadForEdit = async () => {
  try {
    const res = await getScenario(route.params.id)
    const data = res.data
    form.value = {
      project: data.project,
      name: data.name,
      description: data.description,
      mode: data.mode,
      locustfile: data.locustfile || '',
      default_users: data.default_users,
      default_spawn_rate: data.default_spawn_rate,
      default_run_time: data.default_run_time
    }
    // 历史快照里存的是 request_id（C 方案的接口来源改造后）；
    // 更早的手填场景没有 request_id，无法回填，提示重新选择
    const tasks = (data.form_config && data.form_config.tasks) || []
    const withId = tasks.filter((t) => t.request_id)
    selected.value = withId.map((t) => ({ request_id: t.request_id, weight: t.weight || 1 }))
    if (tasks.length && !withId.length) {
      ElMessage.warning('该场景是早期手工录入的接口，已无法回填，请重新从项目接口列表选择')
    }
    if (form.value.project) await loadProjectRequests()
    if (selected.value.length) await fetchPreview()
  } catch (error) {
    ElMessage.error('加载场景失败: ' + (error.message || '未知错误'))
    router.push('/perf-testing/scenarios')
  }
}

onMounted(async () => {
  try {
    const res = await getProjects({ page_size: 100 })
    projectList.value = res.data.results || res.data || []
  } catch (e) {
    projectList.value = []
  }
  if (isEdit.value) {
    await loadForEdit()
  }
})
</script>

<style scoped lang="scss">
.scenario-editor {
  padding: 20px;
}

.page-header {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 20px;

  .page-title {
    margin: 0;
    font-size: 20px;
    font-weight: 600;
    color: #303133;
  }
}

.form-card {
  .task-editor {
    width: 100%;

    .task-hint {
      font-size: 12px;
      color: #909399;
      margin-top: 8px;
      line-height: 1.7;
    }

    .cell-sub {
      font-size: 12px;
      color: #909399;
      line-height: 1.5;
    }

    code {
      background: #f5f5f5;
      padding: 1px 4px;
      border-radius: 3px;
    }
  }

  .scope-note {
    font-size: 12px;
    color: #606266;
    line-height: 1.9;

    code {
      background: #f5f5f5;
      padding: 1px 4px;
      border-radius: 3px;
    }

    .scope-unsupported {
      color: #e6a23c;
    }
  }

  .opt-method {
    display: inline-block;
    min-width: 46px;
    color: #409eff;
    font-weight: 600;
  }

  .opt-url {
    float: right;
    margin-left: 12px;
    color: #909399;
    font-size: 12px;
  }

  .code-editor {
    :deep(textarea) {
      font-family: 'Courier New', Courier, monospace;
      font-size: 13px;
      line-height: 1.5;
    }
  }
}
</style>
