<template>
  <div class="page-container">
    <div class="page-title">
      接口规则库
      <el-button type="primary" @click="openCreate" style="float: right">新建规则</el-button>
    </div>

    <el-card v-loading="loading">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        class="tip-alert"
        title="规则库决定接口安全测试「注入什么」与「怎么判定命中」"
        description="内置规则覆盖 SQL 注入 / XSS / 路径穿越 / 命令注入 / 越权 / 未授权 / 敏感信息泄露 七类，不可修改删除；如需调整请新建自定义规则。风险等级为「危险」的规则默认不执行，需在执行时显式放行。"
      />

      <el-form inline class="filter-form">
        <el-form-item label="类别">
          <el-select v-model="filter.category" placeholder="全部" clearable style="width: 170px">
            <el-option v-for="c in categories" :key="c.value" :label="c.label" :value="c.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="风险">
          <el-select v-model="filter.risk_level" placeholder="全部" clearable style="width: 140px">
            <el-option label="安全" value="safe" />
            <el-option label="危险" value="dangerous" />
          </el-select>
        </el-form-item>
        <el-form-item label="来源">
          <el-select v-model="filter.source" placeholder="全部" clearable style="width: 130px">
            <el-option label="内置" value="builtin" />
            <el-option label="自定义" value="custom" />
          </el-select>
        </el-form-item>
        <el-form-item label="项目自定义">
          <ProjectOptions v-model="filter.project" style="width: 180px" />
        </el-form-item>
        <el-form-item>
          <el-checkbox v-model="filter.activeOnly">仅看启用</el-checkbox>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="onSearch">查询</el-button>
        </el-form-item>
      </el-form>

      <el-table :data="rows" stripe>
        <el-table-column label="类别" width="150">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ row.category_display || categoryLabel(row.category) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="规则名称" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{ row.name }}</span>
            <el-tag v-if="row.is_builtin" size="small" type="info" style="margin-left: 6px">内置</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="严重度" width="100">
          <template #default="{ row }">
            <el-tag :type="severityType(row.severity)" size="small">{{ severityLabel(row.severity) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="风险等级" width="110">
          <template #default="{ row }">
            <el-tag :type="row.risk_level === 'dangerous' ? 'danger' : 'success'" size="small">
              {{ row.risk_level_display || (row.risk_level === 'dangerous' ? '危险' : '安全') }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="判定方式" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <code class="matcher">{{ matcherText(row.matcher) }}</code>
          </template>
        </el-table-column>
        <el-table-column label="适用范围" width="130">
          <template #default="{ row }">
            <span v-if="!row.project" style="color: #909399">全局</span>
            <span v-else>{{ row.project_name || `#${row.project}` }}</span>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="80">
          <template #default="{ row }">
            <el-switch
              :model-value="row.is_active"
              :disabled="row.is_builtin"
              @change="(v) => toggleActive(row, v)"
            />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <template v-if="row.is_builtin">
              <el-tooltip content="内置规则不可修改，如需调整请新建自定义规则" placement="top">
                <span class="locked">只读</span>
              </el-tooltip>
            </template>
            <template v-else>
              <el-button text type="primary" @click="openEdit(row)">编辑</el-button>
              <el-button text type="danger" @click="del(row)">删除</el-button>
            </template>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :page-sizes="[20, 50, 100]"
        :total="total"
        layout="total, sizes, prev, pager, next"
        @current-change="load"
        @size-change="load"
        style="margin-top: 16px; text-align: right"
      />
    </el-card>

    <!-- 新建 / 编辑 -->
    <el-dialog v-model="dialog.visible" :title="dialog.isEdit ? '编辑规则' : '新建规则'" width="680px">
      <el-form :model="form" label-width="110px">
        <el-form-item label="规则名称" required>
          <el-input v-model="form.name" maxlength="200" show-word-limit placeholder="例如：登录接口 SQL 注入探测" />
        </el-form-item>
        <el-form-item label="类别" required>
          <el-select v-model="form.category" style="width: 100%">
            <el-option v-for="c in categories" :key="c.value" :label="c.label" :value="c.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="适用范围">
          <ProjectOptions v-model="form.project" style="width: 100%" />
          <div class="hint">留空表示全局规则（所有项目可见）</div>
        </el-form-item>
        <el-form-item label="Payload 模板" required>
          <el-input
            v-model="form.payload_template"
            type="textarea"
            :rows="3"
            placeholder="写入参数/请求体的注入内容；IDOR 用逗号分隔的替换值，如 1,999"
          />
          <div class="hint">SQL/XSS/穿越/命令注入支持 <code v-pre>{{param}}</code> 占位符</div>
        </el-form-item>
        <el-form-item label="严重度" required>
          <el-select v-model="form.severity" style="width: 100%">
            <el-option v-for="s in severities" :key="s" :label="severityLabel(s)" :value="s" />
          </el-select>
        </el-form-item>
        <el-form-item label="风险等级" required>
          <el-radio-group v-model="form.risk_level">
            <el-radio value="safe">安全（只读无副作用）</el-radio>
            <el-radio value="dangerous">危险（可能写数据）</el-radio>
          </el-radio-group>
          <div class="hint">
            标记为「危险」的规则在扫描时默认跳过，需在执行时显式放行。
          </div>
        </el-form-item>
        <el-form-item label="判定方式" required>
          <el-select v-model="form.matcher.type" style="width: 100%">
            <el-option label="regular expression —— 正则匹配响应体" value="regex" />
            <el-option label="status —— 按状态码判定" value="status" />
            <el-option label="jsonpath —— 按 JSON 字段取值判定" value="jsonpath" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.matcher.type !== 'status'" label="匹配表达式" required>
          <el-input
            v-model="form.matcher.expr"
            :placeholder="form.matcher.type === 'jsonpath' ? '例如 $.data.user.id' : '例如 SQL syntax.*MySQL'"
          />
        </el-form-item>
        <el-form-item v-else label="期望状态码" required>
          <el-input v-model="form.matcher.expr" placeholder="例如 200，或 200,201" />
        </el-form-item>
        <el-form-item label="期望结果">
          <el-radio-group v-model="form.matcher.expect">
            <el-radio :value="true">命中（响应出现该特征）</el-radio>
            <el-radio :value="false">未命中（响应不应出现该特征）</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="form.description" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.is_active" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="dialog.saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { secApi } from '@/api/securityTesting'
import ProjectOptions from '@/components/ProjectOptions.vue'

const categories = [
  { value: 'sqli', label: 'SQL 注入' },
  { value: 'xss', label: '跨站脚本 XSS' },
  { value: 'path_traversal', label: '路径穿越' },
  { value: 'cmdi', label: '命令注入' },
  { value: 'idor', label: '越权访问 IDOR' },
  { value: 'unauth', label: '未授权访问' },
  { value: 'sensitive_leak', label: '敏感信息泄露' }
]
const severities = ['critical', 'high', 'medium', 'low', 'info']

const loading = ref(false)
const rows = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)

const filter = reactive({ category: '', risk_level: '', source: '', project: null, activeOnly: false })

const dialog = reactive({ visible: false, isEdit: false, saving: false, id: null })
const form = reactive({
  name: '', category: 'sqli', project: null, payload_template: '',
  severity: 'medium', risk_level: 'safe', description: '', is_active: true,
  matcher: { type: 'regex', expr: '', expect: true }
})

const categoryLabel = (c) => categories.find((x) => x.value === c)?.label || c
const severityLabel = (s) => ({ critical: '严重', high: '高危', medium: '中危', low: '低危', info: '提示' }[s] || s)
const severityType = (s) => ({ critical: 'danger', high: 'danger', medium: 'warning', low: 'info', info: 'info' }[s] || '')
const matcherText = (m) => {
  if (!m || !m.type) return '-'
  const neg = m.expect === false ? '（反向）' : ''
  return m.type === 'status' ? `状态码 = ${m.expr}${neg}` : `${m.type}: ${m.expr}${neg}`
}

const load = async () => {
  loading.value = true
  try {
    const params = { page: page.value, page_size: pageSize.value }
    if (filter.category) params.category = filter.category
    if (filter.risk_level) params.risk_level = filter.risk_level
    if (filter.source === 'builtin') params.is_builtin = true
    if (filter.source === 'custom') params.is_builtin = false
    if (filter.activeOnly) params.is_active = true
    if (filter.project) params.project = filter.project
    const { data } = await secApi.listApiSecurityRules(params)
    rows.value = data.results || data
    total.value = data.count || rows.value.length
  } catch (e) {
    console.error(e)
    ElMessage.error(e?.response?.data?.detail || '规则加载失败')
  } finally {
    loading.value = false
  }
}

const onSearch = () => {
  page.value = 1
  load()
}

const resetForm = () => {
  Object.assign(form, {
    name: '', category: 'sqli', project: filter.project || null, payload_template: '',
    severity: 'medium', risk_level: 'safe', description: '', is_active: true,
    matcher: { type: 'regex', expr: '', expect: true }
  })
}

const openCreate = () => {
  resetForm()
  dialog.isEdit = false
  dialog.id = null
  dialog.visible = true
}

const openEdit = (row) => {
  resetForm()
  dialog.isEdit = true
  dialog.id = row.id
  Object.assign(form, {
    name: row.name,
    category: row.category,
    project: row.project ?? null,
    payload_template: row.payload_template,
    severity: row.severity,
    risk_level: row.risk_level,
    description: row.description || '',
    is_active: row.is_active,
    matcher: {
      type: row.matcher?.type || 'regex',
      expr: row.matcher?.expr || '',
      expect: row.matcher?.expect !== false
    }
  })
  dialog.visible = true
}

const save = async () => {
  if (!form.name?.trim()) return ElMessage.warning('请输入规则名称')
  if (!form.payload_template?.trim()) return ElMessage.warning('请输入 Payload 模板')
  if (form.matcher.type !== 'status' && !form.matcher.expr?.trim()) {
    return ElMessage.warning('请填写匹配表达式')
  }
  if (form.matcher.type === 'status' && !String(form.matcher.expr || '').trim()) {
    return ElMessage.warning('请填写期望状态码')
  }
  dialog.saving = true
  try {
    const payload = { ...form, matcher: { ...form.matcher } }
    if (dialog.isEdit) {
      await secApi.updateApiSecurityRule(dialog.id, payload)
      ElMessage.success('已保存')
    } else {
      await secApi.createApiSecurityRule(payload)
      ElMessage.success('已创建')
    }
    dialog.visible = false
    load()
  } catch (e) {
    console.error(e)
    const detail = e?.response?.data
    ElMessage.error(
      typeof detail === 'object' ? Object.values(detail).flat().join('；') : detail?.detail || '保存失败'
    )
  } finally {
    dialog.saving = false
  }
}

const toggleActive = async (row, value) => {
  try {
    await secApi.updateApiSecurityRule(row.id, { is_active: value })
    row.is_active = value
    ElMessage.success(value ? '已启用' : '已停用')
  } catch (e) {
    console.error(e)
    ElMessage.error(e?.response?.data?.detail || '操作失败')
    load()
  }
}

const del = async (row) => {
  try {
    await ElMessageBox.confirm(`确认删除规则「${row.name}」？`, '删除确认', {
      confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning'
    })
    await secApi.deleteApiSecurityRule(row.id)
    ElMessage.success('已删除')
    load()
  } catch (e) {
    if (e !== 'cancel') {
      console.error(e)
      ElMessage.error(e?.response?.data?.detail || '删除失败')
    }
  }
}

onMounted(load)
</script>

<style scoped>
.page-title {
  font-size: 24px;
  font-weight: 600;
  color: #303133;
  margin-bottom: 16px;
}
.tip-alert { margin-bottom: 16px; }
.filter-form { margin-bottom: 8px; }
.matcher { font-size: 12px; color: #606266; background: #f5f7fa; padding: 2px 6px; border-radius: 3px; }
.locked { font-size: 12px; color: #c0c4cc; }
.hint { font-size: 12px; color: #909399; line-height: 1.5; margin-top: 4px; }
</style>
