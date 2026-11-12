<template>
  <div class="page-container">
    <div class="page-title">
      漏洞详情
      <el-button @click="$router.back()" style="float: right">返回</el-button>
    </div>

    <el-card v-loading="loading" v-if="finding">
      <el-descriptions :column="2" border>
        <el-descriptions-item label="标题" :span="2">{{ finding.title }}</el-descriptions-item>
        <el-descriptions-item label="严重度">
          <el-tag :type="severityType(finding.severity)">{{ severityLabel(finding.severity) }}</el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="引擎">{{ engineLabel(finding.engine) }}</el-descriptions-item>
        <el-descriptions-item label="规则ID">{{ finding.rule_id || '-' }}</el-descriptions-item>
        <el-descriptions-item label="状态">
          <el-tag :type="finding.status === 'open' ? 'danger' : 'info'">{{ statusLabel(finding.status) }}</el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="目标" :span="2">{{ finding.target }}</el-descriptions-item>
        <el-descriptions-item label="位置" :span="2">{{ finding.location }}</el-descriptions-item>
        <el-descriptions-item label="CWE">{{ finding.cwe || '-' }}</el-descriptions-item>
        <el-descriptions-item label="CVE">{{ finding.cve || '-' }}</el-descriptions-item>
        <el-descriptions-item label="描述" :span="2">{{ finding.description }}</el-descriptions-item>
        <!-- 同一问题（同指纹）每次扫描各存一条观测记录：这里给出聚合信息 -->
        <el-descriptions-item label="出现次数">
          <el-tag v-if="(finding.seen_count || 1) > 1" size="small" type="warning">
            已出现 {{ finding.seen_count }} 次
          </el-tag>
          <span v-else>1 次</span>
        </el-descriptions-item>
        <el-descriptions-item label="首次发现">
          {{ formatDate(finding.group_first_seen_at || finding.first_seen_at) }}
        </el-descriptions-item>
        <el-descriptions-item label="本次观测">
          {{ formatDate(finding.first_seen_at) }}
        </el-descriptions-item>
        <el-descriptions-item label="指纹" :span="2"><code>{{ finding.fingerprint }}</code></el-descriptions-item>
      </el-descriptions>

      <h3 style="margin-top: 20px">原始数据（敏感）</h3>
      <pre class="raw">{{ JSON.stringify(finding.raw, null, 2) }}</pre>

      <div style="margin-top: 16px">
        <el-button v-if="finding.status === 'open'" type="warning" @click="ignore">加入白名单</el-button>
        <el-button v-if="finding.status !== 'fixed'" type="primary" plain @click="markFixed">
          标记已修复
        </el-button>
      </div>
      <el-alert
        v-if="notice"
        type="warning"
        :closable="false"
        show-icon
        style="margin-top: 12px"
        :title="notice"
      />
    </el-card>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { secApi } from '@/api/securityTesting'
import { askIgnoreExpiry, askIgnoreReason } from '@/utils/findingReason'

const route = useRoute()
const router = useRouter()
const loading = ref(false)
const finding = ref(null)
const notice = ref('')

const severityLabel = (s) => ({ critical: '严重', high: '高危', medium: '中危', low: '低危', info: '提示' }[s] || s)
const severityType = (s) => ({ critical: 'danger', high: 'danger', medium: 'warning', low: 'info', info: 'info' }[s] || '')
const engineLabel = (e) => ({ semgrep: 'Semgrep', bandit: 'Bandit', detect_secrets: 'detect-secrets', pip_audit: 'pip-audit', npm_audit: 'npm audit', api_security: '接口安全' }[e] || e)
const statusLabel = (s) => ({ open: '待处理', ignored: '已忽略', fixed: '已修复' }[s] || s)
const formatDate = (d) => d ? new Date(d).toLocaleString('zh-CN', { hour12: false }) : ''

const load = async () => {
  loading.value = true
  try {
    const { data } = await secApi.getFinding(route.params.id)
    finding.value = data
  } finally {
    loading.value = false
  }
}

const ignore = async () => {
  let reason = 'false_positive'
  try {
    const res = await ElMessageBox.prompt('请选择忽略原因', '加入白名单', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      inputValue: 'false_positive',
      inputOptions: [
        { value: 'false_positive', label: '误报' },
        { value: 'accepted', label: '风险已接受' },
        { value: 'fixed', label: '已修复' }
      ]
    })
    reason = res.value
  } catch (e) {
    return // 取消
  }

  // 可选有效期：0 或留空 = 长期有效（后端 expires_at 到期后**不再**压制漏洞）
  let expiresAt = null
  try {
    const { value: days } = await ElMessageBox.prompt(
      '有效期天数（留空或 0 = 长期有效）', '白名单有效期',
      { confirmButtonText: '确定', cancelButtonText: '取消', inputValue: '' })
    const n = parseInt(days, 10)
    if (Number.isFinite(n) && n > 0) {
      expiresAt = new Date(Date.now() + n * 86400000).toISOString()
    }
  } catch (e) {
    return // 取消 → 整体放弃
  }

  try {
    const { data } = await secApi.ignoreFinding(finding.value.id, { reason, expires_at: expiresAt })
    if (data && data.effective === false) {
      ElMessage.warning('该白名单已过期，不会压制漏洞')
    } else {
      ElMessage.success(expiresAt ? '已加入白名单（到期后自动失效）' : '已加入白名单（长期有效）')
    }
    notice.value = ''
    load()
  } catch (e) {
    console.error(e)
  }
}

// 标记已修复：后端会把**同一指纹的全部观测**一起改（与「加入白名单」作用域对称），
// 否则按指纹聚合的列表里代表行是另一行，用户会以为"改了没用"。
const markFixed = async () => {
  try {
    await ElMessageBox.confirm(
      '同一问题的全部历史观测记录都会被标记为已修复。确定吗？',
      '标记已修复',
      { confirmButtonText: '确定', cancelButtonText: '取消', type: 'info' }
    )
  } catch (e) {
    return
  }
  try {
    const { data } = await secApi.patchFinding(finding.value.id, { status: 'fixed' })
    ElMessage.success(`已标记 ${data.findings_updated ?? 1} 条观测为已修复`)
    notice.value = data.warning || ''
    load()
  } catch (e) {
    console.error(e)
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
.raw {
  background: #f5f7fa;
  padding: 12px;
  border-radius: 4px;
  max-height: 360px;
  overflow: auto;
  font-size: 12px;
}
</style>