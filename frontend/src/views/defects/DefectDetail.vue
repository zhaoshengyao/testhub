<template>
  <div class="defect-detail" v-loading="loading">
    <template v-if="defect">
      <!-- 顶部信息卡 -->
      <el-card shadow="never" class="info-card">
        <div class="detail-header">
          <div>
            <h2>#{{ defect.id }} {{ defect.title }}</h2>
            <div class="meta-tags">
              <el-tag :type="statusTagType(defect.status)">{{ getStatusText(defect.status) }}</el-tag>
              <el-tag :type="severityTagType(defect.severity)">{{ getSeverityText(defect.severity) }}</el-tag>
              <el-tag>{{ getPriorityText(defect.priority) }}</el-tag>
              <el-tag type="info">{{ defect.project_name }}</el-tag>
            </div>
          </div>
          <div class="header-actions">
            <el-button @click="$router.push(`/testcases/defects/${defect.id}/edit`)">{{ $t('common.edit') }}</el-button>
            <el-button @click="$router.back()">{{ $t('common.back') }}</el-button>
          </div>
        </div>
      </el-card>

      <el-row :gutter="12">
        <!-- 左侧：详情 + 评论 -->
        <el-col :span="16">
          <el-card shadow="never" class="section-card">
            <template #header>{{ $t('defects.description') }}</template>
            <div class="description-content">{{ defect.description }}</div>
          </el-card>

          <el-card v-if="defect.steps_to_reproduce || defect.environment" shadow="never" class="section-card">
            <template #header>{{ $t('defects.reproInfo') }}</template>
            <el-descriptions :column="1" border>
              <el-descriptions-item v-if="defect.environment" :label="$t('defects.environment')">{{ defect.environment }}</el-descriptions-item>
              <el-descriptions-item v-if="defect.steps_to_reproduce" :label="$t('defects.stepsToReproduce')">
                <pre>{{ defect.steps_to_reproduce }}</pre>
              </el-descriptions-item>
              <el-descriptions-item v-if="defect.expected_result" :label="$t('defects.expectedResult')">{{ defect.expected_result }}</el-descriptions-item>
              <el-descriptions-item v-if="defect.actual_result" :label="$t('defects.actualResult')">{{ defect.actual_result }}</el-descriptions-item>
            </el-descriptions>
          </el-card>

          <!-- 评论 -->
          <el-card shadow="never" class="section-card">
            <template #header>{{ $t('defects.comments') }} ({{ defect.comment_count }})</template>
            <div v-for="c in comments" :key="c.id" class="comment-item">
              <div class="comment-header">
                <strong>{{ c.author?.username || '?' }}</strong>
                <span class="comment-time">{{ formatDate(c.created_at) }}</span>
              </div>
              <div class="comment-content">{{ c.content }}</div>
            </div>
            <div v-if="comments.length === 0" class="empty-tip">{{ $t('defects.noComments') }}</div>
            <el-divider />
            <div class="comment-input">
              <el-input v-model="newComment" type="textarea" :rows="2" :placeholder="$t('defects.commentPlaceholder')" />
              <el-button type="primary" size="small" @click="submitComment" :disabled="!newComment.trim()">{{ $t('defects.submitComment') }}</el-button>
            </div>
          </el-card>
        </el-col>

        <!-- 右侧：操作面板 -->
        <el-col :span="8">
          <el-card shadow="never" class="section-card">
            <template #header>{{ $t('defects.actions') }}</template>
            <el-descriptions :column="1" border size="small">
              <el-descriptions-item :label="$t('defects.reporter')">{{ defect.created_by?.username || '-' }}</el-descriptions-item>
              <el-descriptions-item :label="$t('defects.assignee')">{{ defect.assignee?.username || '-' }}</el-descriptions-item>
              <el-descriptions-item :label="$t('defects.createdAt')">{{ formatDate(defect.created_at) }}</el-descriptions-item>
              <el-descriptions-item :label="$t('defects.updatedAt')">{{ formatDate(defect.updated_at) }}</el-descriptions-item>
            </el-descriptions>

            <el-divider />

            <div class="status-actions">
              <p>{{ $t('defects.changeStatus') }}:</p>
              <el-select v-model="newStatus" style="width: 100%; margin-bottom: 8px">
                <el-option v-for="s in statusOptions" :key="s.value" :label="s.label" :value="s.value" />
              </el-select>
              <el-input v-model="statusComment" type="textarea" :rows="2" :placeholder="$t('defects.statusCommentPlaceholder')" style="margin-bottom: 8px" />
              <el-button type="primary" @click="changeStatus" :disabled="!newStatus || newStatus === defect.status" style="width: 100%">{{ $t('defects.confirmChange') }}</el-button>
            </div>
          </el-card>

          <!-- 变更历史 -->
          <el-card shadow="never" class="section-card">
            <template #header>{{ $t('defects.history') }}</template>
            <el-timeline>
              <el-timeline-item v-for="h in history" :key="h.id" :timestamp="formatDate(h.changed_at)" placement="top">
                <p><strong>{{ h.changed_by?.username || '?' }}</strong> {{ $t('defects.changed') }} {{ h.field }}</p>
                <p class="history-values">{{ h.old_value || '-' }} → {{ h.new_value || '-' }}</p>
              </el-timeline-item>
            </el-timeline>
            <div v-if="history.length === 0" class="empty-tip">{{ $t('defects.noHistory') }}</div>
          </el-card>
        </el-col>
      </el-row>
    </template>
  </div>
</template>

<script setup>
import { ref, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { getDefect, getDefectHistory, changeDefectStatus, getDefectComments, createDefectComment } from '@/api/defects'

const route = useRoute()
const { t } = useI18n()
const loading = ref(true)
const defect = ref(null)
const comments = ref([])
const history = ref([])
const newStatus = ref('')
const statusComment = ref('')
const newComment = ref('')

const statusOptions = [
  { value: 'open', label: t('defects.statusOpen') },
  { value: 'in_progress', label: t('defects.statusInProgress') },
  { value: 'resolved', label: t('defects.statusResolved') },
  { value: 'closed', label: t('defects.statusClosed') },
  { value: 'reopened', label: t('defects.statusReopened') },
]
const statusTagType = (s) => ({ open: 'danger', in_progress: 'warning', resolved: 'success', closed: 'info', reopened: 'danger' }[s] || '')
const severityTagType = (s) => ({ critical: 'danger', major: 'danger', minor: 'warning', trivial: 'info' }[s] || '')
const getStatusText = (s) => statusOptions.find(o => o.value === s)?.label || s
const getSeverityText = (s) => ({ critical: t('defects.severityCritical'), major: t('defects.severityMajor'), minor: t('defects.severityMinor'), trivial: t('defects.severityTrivial') }[s] || s)
const getPriorityText = (p) => ({ urgent: t('defects.priorityUrgent'), high: t('defects.priorityHigh'), medium: t('defects.priorityMedium'), low: t('defects.priorityLow') }[p] || p)
const formatDate = (dt) => dt ? new Date(dt).toLocaleString('zh-CN', { hour12: false }) : ''

const fetchDefect = async () => {
  try {
    const resp = await getDefect(route.params.id)
    defect.value = resp.data
    newStatus.value = defect.value.status
  } catch { ElMessage.error(t('defects.fetchFailed')) }
  finally { loading.value = false }
}

const fetchComments = async () => {
  try { const resp = await getDefectComments(route.params.id); comments.value = resp.data.results || resp.data } catch { /* ignore */ }
}

const fetchHistory = async () => {
  try { const resp = await getDefectHistory(route.params.id); history.value = resp.data } catch { /* ignore */ }
}

const changeStatus = async () => {
  try {
    const resp = await changeDefectStatus(route.params.id, newStatus.value, statusComment.value)
    defect.value = resp.data
    statusComment.value = ''
    fetchComments()
    fetchHistory()
    ElMessage.success(t('defects.statusChanged'))
  } catch { ElMessage.error(t('defects.changeStatusFailed')) }
}

const submitComment = async () => {
  try {
    await createDefectComment({ defect: route.params.id, content: newComment.value })
    newComment.value = ''
    fetchComments()
    ElMessage.success(t('defects.commentAdded'))
  } catch { ElMessage.error(t('defects.commentFailed')) }
}

onMounted(() => { fetchDefect(); fetchComments(); fetchHistory() })

// 同路由不同记录跳转时重新加载详情
watch(() => route.params.id, () => { fetchDefect(); fetchComments(); fetchHistory() })
</script>

<style scoped>
.info-card { margin-bottom: 12px; }
.detail-header { display: flex; justify-content: space-between; align-items: flex-start; }
.detail-header h2 { margin: 0 0 8px 0; font-size: 18px; }
.meta-tags { display: flex; gap: 6px; flex-wrap: wrap; }
.header-actions { display: flex; gap: 8px; }
.section-card { margin-bottom: 12px; }
.description-content { white-space: pre-wrap; }
.comment-item { margin-bottom: 12px; padding-bottom: 12px; border-bottom: 1px solid #f0f0f0; }
.comment-header { display: flex; justify-content: space-between; margin-bottom: 4px; }
.comment-time { color: #999; font-size: 12px; }
.comment-content { white-space: pre-wrap; }
.comment-input { display: flex; flex-direction: column; gap: 8px; }
.empty-tip { color: #999; text-align: center; padding: 16px; }
.history-values { color: #666; font-size: 12px; margin: 4px 0; }
.status-actions p { margin: 0 0 8px 0; color: #606266; }
pre { white-space: pre-wrap; margin: 0; }
</style>
