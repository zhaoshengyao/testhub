<template>
  <div class="page-container">
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>{{ $t('automationFlow.flowList') }}</span>
          <el-button link type="primary" @click="$router.push('/testcases')">
            {{ $t('automationFlow.noFlowsTip') }}
          </el-button>
        </div>
      </template>

      <el-table :data="flows" v-loading="loading" stripe>
        <el-table-column :label="$t('automationFlow.flowId')" width="180">
          <template #default="{ row }">
            <el-link type="primary" @click="$router.push(`/ai-generation/automation-flows/${row.id}`)">
              {{ row.id.slice(0, 8) }}
            </el-link>
          </template>
        </el-table-column>
        <el-table-column prop="project_name" :label="$t('automationFlow.projectName')" min-width="140" show-overflow-tooltip />
        <el-table-column prop="creator_name" :label="$t('automationFlow.creator')" width="100" />
        <el-table-column :label="$t('automationFlow.flowStatus')" width="140">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)" size="small">
              {{ $t(`automationFlow.status.${row.status}`) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column :label="$t('automationFlow.progress')" width="120">
          <template #default="{ row }">
            <el-progress :percentage="row.progress || 0" :stroke-width="10" />
          </template>
        </el-table-column>
        <el-table-column :label="$t('automationFlow.caseCount')" width="80">
          <template #default="{ row }">
            {{ (row.source_case_ids || []).length }}
          </template>
        </el-table-column>
        <el-table-column :label="$t('automationFlow.uiGenerated')" width="90">
          <template #default="{ row }">
            {{ (row.artifacts?.case_map ? Object.values(row.artifacts.case_map).filter(v => v.status === 'generated').length : 0) }}
          </template>
        </el-table-column>
        <el-table-column :label="$t('automationFlow.needsBinding')" width="100">
          <template #default="{ row }">
            <span :class="{ 'binding-warn': (row.artifacts?.needs_manual_binding || 0) > 0 }">
              {{ row.artifacts?.needs_manual_binding || 0 }}
            </span>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" :label="$t('automationFlow.createdAt')" width="165">
          <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column :label="$t('automationFlow.actions')" width="200" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="$router.push(`/ai-generation/automation-flows/${row.id}`)">
              {{ $t('automationFlow.viewDetail') }}
            </el-button>
            <el-popconfirm :title="$t('automationFlow.retryConfirm')" @confirm="retryFlow(row)">
              <template #reference>
                <el-button link type="warning" size="small" :disabled="!isRerunnable(row)">
                  {{ $t('automationFlow.retry') }}
                </el-button>
              </template>
            </el-popconfirm>
            <el-popconfirm :title="$t('automationFlow.deleteConfirm')" @confirm="deleteFlow(row)">
              <template #reference>
                <el-button link type="danger" size="small">{{ $t('automationFlow.delete') }}</el-button>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>

      <div class="pagination-wrapper">
        <el-pagination
          v-model:current-page="page"
          :page-size="pageSize"
          :total="total"
          layout="total, prev, pager, next"
          @current-change="fetchFlows"
        />
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { deleteFlow as deleteFlowApi, getFlows, retryFlow as retryFlowApi, statusTagType, isActiveStatus } from '@/api/automationFlow'

const { t } = useI18n()
const flows = ref([])
const loading = ref(false)
const page = ref(1)
const pageSize = 20
const total = ref(0)

const isRerunnable = (row) => ['failed', 'cancelled', 'completed'].includes(row.status)

const formatTime = (ts) => {
  if (!ts) return '-'
  return String(ts).replace('T', ' ').slice(0, 19)
}

let timer = null

async function fetchFlows() {
  loading.value = true
  try {
    const res = await getFlows({ page: page.value, page_size: pageSize })
    flows.value = res.data.results || res.data || []
    total.value = res.data.count ?? flows.value.length
  } catch (e) {
    console.error('fetch flows failed', e)
  } finally {
    loading.value = false
  }
}

async function retryFlow(row) {
  try {
    await retryFlowApi(row.id)
    ElMessage.success(t('automationFlow.started'))
    fetchFlows()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e))
  }
}

async function deleteFlow(row) {
  try {
    await deleteFlowApi(row.id)
    ElMessage.success(t('common.deleteSuccess') || '删除成功')
    fetchFlows()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e))
  }
}

const hasActive = computed(() => flows.value.some(f => isActiveStatus(f.status)))

onMounted(() => {
  fetchFlows()
  timer = setInterval(() => {
    if (hasActive.value) fetchFlows()
  }, 5000)
})

onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
.page-container {
  padding: 20px;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.binding-warn {
  color: #e6a23c;
  font-weight: 600;
}

.pagination-wrapper {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
}
</style>
