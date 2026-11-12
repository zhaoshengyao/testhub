<template>
  <div class="automation-testing">
    <div class="header">
      <h3>{{ $t('apiTesting.automation.title') }}</h3>
      <el-button type="primary" @click="showCreateSuiteDialog = true">
        <el-icon><Plus /></el-icon>
        {{ $t('apiTesting.automation.createSuite') }}
      </el-button>
    </div>

    <div class="content-layout">
      <!-- 左侧项目选择和测试套件列�?-->
      <div class="sidebar">
        <div class="project-selector">
          <el-select
            v-model="selectedProject"
            :placeholder="$t('apiTesting.common.selectProject')"
            @change="onProjectChange"
            style="width: 100%;"
          >
            <ProjectOptions :projects="projects" />
          </el-select>
        </div>
        
        <div class="suite-list">
          <div class="list-header">
            <span>{{ $t('apiTesting.automation.testSuites') }}</span>
            <el-button size="small" text @click="loadTestSuites">
              <el-icon><Refresh /></el-icon>
            </el-button>
          </div>
          
          <el-scrollbar height="400px">
            <div
              v-for="suite in testSuites"
              :key="suite.id"
              class="suite-item"
              :class="{ active: selectedSuite?.id === suite.id }"
              @click="selectSuite(suite)"
            >
              <div class="suite-info">
                <div class="suite-name">{{ suite.name }}</div>
                <div class="suite-meta">
                  {{ $t('apiTesting.automation.requestCount', { n: suite.suite_requests?.length || 0 }) }}
                </div>
              </div>
              <el-dropdown @command="handleSuiteAction" trigger="click">
                <el-button size="small" text>
                  <el-icon><MoreFilled /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item :command="{ action: 'run', suite }">{{ $t('apiTesting.automation.run') }}</el-dropdown-item>
                    <el-dropdown-item :command="{ action: 'edit', suite }">{{ $t('apiTesting.common.edit') }}</el-dropdown-item>
                    <el-dropdown-item :command="{ action: 'duplicate', suite }">{{ $t('apiTesting.common.copy') }}</el-dropdown-item>
                    <el-dropdown-item :command="{ action: 'delete', suite }" divided>{{ $t('apiTesting.common.delete') }}</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </el-scrollbar>
        </div>
      </div>

      <!-- 右侧测试套件详情 -->
      <div class="main-content">
        <div v-if="!selectedSuite" class="empty-state">
          <el-empty :description="$t('apiTesting.automation.selectSuiteHint')" />
        </div>
        
        <div v-else class="suite-detail">
          <!-- 濂椾欢淇℃伅 -->
          <div class="suite-header">
            <div class="suite-title">
              <h4>{{ selectedSuite.name }}</h4>
              <div class="suite-actions">
                <el-button type="success" @click="runTestSuite(selectedSuite)" :loading="running">
                  <el-icon><VideoPlay /></el-icon>
                  {{ $t('apiTesting.automation.runTest') }}
                </el-button>
                <el-button @click="syncCurrentSuite" :loading="syncingSuite">
                  <el-icon><Refresh /></el-icon>
                  {{ tr('apiTesting.automation.syncSuiteConfig', '配置同步') }}
                </el-button>
                <el-button @click="editSuite(selectedSuite)">
                  <el-icon><Edit /></el-icon>
                  {{ $t('apiTesting.common.edit') }}
                </el-button>
              </div>
            </div>
            <div class="suite-description">
              {{ selectedSuite.description || $t('apiTesting.automation.noDescription') }}
            </div>
            <div class="suite-meta">
              <el-tag size="small">{{ getEnvironmentName(selectedSuite.environment) }}</el-tag>
              <span class="meta-text">{{ $t('apiTesting.automation.creator') }}{{ selectedSuite.created_by?.username }}</span>
              <span class="meta-text">{{ $t('apiTesting.automation.createTime') }}{{ formatDate(selectedSuite.created_at) }}</span>
            </div>
          </div>

          <!-- 请求列表 -->
          <div class="requests-section">
            <div class="section-header">
              <h5>{{ $t('apiTesting.automation.testRequests') }}</h5>
              <el-button size="small" @click="showAddRequest">
                <el-icon><Plus /></el-icon>
                {{ $t('apiTesting.automation.addRequest') }}
              </el-button>
            </div>
            
            <el-table :data="selectedSuite.suite_requests" style="width: 100%">
              <el-table-column type="index" width="50" />
              <el-table-column prop="request.name" :label="$t('apiTesting.automation.requestName')" min-width="200" />
              <el-table-column prop="request.method" :label="$t('apiTesting.automation.method')" width="80">
                <template #default="scope">
                  <el-tag :type="getMethodType(scope.row.request.method)" size="small">
                    {{ scope.row.request.method }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="request.url" label="URL" min-width="300" show-overflow-tooltip>
                <template #default="scope">
                  {{ formatRequestUrl(scope.row.request?.url) }}
                </template>
              </el-table-column>
              <el-table-column prop="enabled" :label="$t('apiTesting.automation.enabled')" width="80">
                <template #default="scope">
                  <el-switch
                    v-model="scope.row.enabled"
                    @change="updateRequestEnabled(scope.row)"
                  />
                </template>
              </el-table-column>
              <el-table-column :label="$t('apiTesting.automation.assertions')" width="100">
                <template #default="scope">
                  {{ $t('apiTesting.automation.assertionCount', { n: scope.row.assertions?.length || 0 }) }}
                </template>
              </el-table-column>
              <el-table-column :label="$t('apiTesting.automation.extractors')" width="100">
                <template #default="scope">
                  {{ scope.row.extractors?.length || 0 }}
                </template>
              </el-table-column>
              <el-table-column :label="$t('apiTesting.common.operation')" width="150">
                <template #default="scope">
                  <el-button link type="primary" @click="editAssertions(scope.row)" size="small">
                    {{ tr('apiTesting.automation.editStepConfig', 'Edit Step') }}
                  </el-button>
                  <el-button link type="danger" @click="removeRequest(scope.row)" size="small">
                    {{ $t('apiTesting.automation.remove') }}
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </div>

          <!-- 执行历史 -->
          <div class="executions-section">
            <div class="section-header">
              <h5>{{ $t('apiTesting.automation.executionHistory') }}</h5>
              <el-button size="small" @click="loadExecutions">
                <el-icon><Refresh /></el-icon>
                {{ $t('apiTesting.automation.refresh') }}
              </el-button>
            </div>

            <el-table :data="executions" v-loading="executionsLoading">
              <el-table-column prop="status" :label="$t('apiTesting.common.status')" width="100">
                <template #default="scope">
                  <el-tag :type="getStatusType(scope.row.status)">
                    {{ getStatusText(scope.row.status) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="total_requests" :label="$t('apiTesting.automation.totalRequests')" width="100" />
              <el-table-column prop="passed_requests" :label="$t('apiTesting.automation.passedCount')" width="100">
                <template #default="scope">
                  <span style="color: #67c23a">{{ scope.row.passed_requests }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="failed_requests" :label="$t('apiTesting.automation.failedCount')" width="100">
                <template #default="scope">
                  <span style="color: #f56c6c">{{ scope.row.failed_requests }}</span>
                </template>
              </el-table-column>
              <el-table-column :label="$t('apiTesting.automation.averageTime')" width="120">
                <template #default="scope">
                  {{ getAverageExecutionTime(scope.row) }}
                </template>
              </el-table-column>
              <el-table-column prop="executed_by.username" :label="$t('apiTesting.automation.executor')" width="120" />
              <el-table-column prop="created_at" :label="$t('apiTesting.automation.executionTime')" width="160">
                <template #default="scope">
                  {{ formatDate(scope.row.created_at) }}
                </template>
              </el-table-column>
              <el-table-column :label="$t('apiTesting.common.operation')" width="120">
                <template #default="scope">
                  <el-button link type="primary" @click="viewExecutionDetail(scope.row)" size="small">
                    {{ $t('apiTesting.automation.viewDetails') }}
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </div>
      </div>
    </div>

    <!-- 创建/编辑测试套件对话�?-->
    <el-dialog
      v-model="showCreateSuiteDialog"
      :title="editingSuite ? $t('apiTesting.automation.editSuite') : $t('apiTesting.automation.createSuite')"
      width="600px"
      :close-on-click-modal="false"
      @close="resetSuiteForm"
    >
      <el-form
        ref="suiteFormRef"
        :model="suiteForm"
        :rules="suiteRules"
        label-width="100px"
      >
        <el-form-item :label="$t('apiTesting.automation.suiteName')" prop="name">
          <el-input v-model="suiteForm.name" :placeholder="$t('apiTesting.automation.inputSuiteName')" />
        </el-form-item>

        <el-form-item :label="$t('apiTesting.automation.suiteDescription')" prop="description">
          <el-input
            v-model="suiteForm.description"
            type="textarea"
            :rows="3"
            :placeholder="$t('apiTesting.automation.inputSuiteDescription')"
          />
        </el-form-item>

        <el-form-item :label="$t('apiTesting.automation.belongProject')" prop="project">
          <el-select v-model="suiteForm.project" :placeholder="$t('apiTesting.automation.selectProject')">
            <ProjectOptions :projects="projects" />
          </el-select>
        </el-form-item>

        <el-form-item :label="$t('apiTesting.automation.executionEnvironment')" prop="environment">
          <el-select v-model="suiteForm.environment" :placeholder="$t('apiTesting.automation.selectEnvironment')" clearable>
            <el-option
              v-for="env in environments"
              :key="env.id"
              :label="env.name"
              :value="env.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item :label="$t('apiTesting.automation.continueOnFailure')" prop="continue_on_failure">
          <el-switch v-model="suiteForm.continue_on_failure" />
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="showCreateSuiteDialog = false">{{ $t('apiTesting.common.cancel') }}</el-button>
        <el-button type="primary" @click="submitSuiteForm" :loading="submittingSuite">
          {{ editingSuite ? $t('apiTesting.common.update') : $t('apiTesting.common.create') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 添加请求对话�?-->
    <el-dialog
      v-model="showAddRequestDialog"
      :title="$t('apiTesting.automation.addRequestToSuite')"
      width="800px"
      :close-on-click-modal="false"
    >
      <div class="add-request-content">
        <div class="request-selector">
          <el-tree
            ref="requestTreeRef"
            :data="requestTree"
            :props="requestTreeProps"
            show-checkbox
            node-key="id"
            :check-on-click-node="false"
            @check="onRequestCheck"
          >
            <template #default="{ node, data }">
              <div class="request-tree-node">
                <el-icon v-if="data.type === 'collection'">
                  <Folder />
                </el-icon>
                <el-icon v-else>
                  <Document />
                </el-icon>
                <span>{{ data.name }}</span>
                <span v-if="data.type === 'request'" class="method-tag" :class="data.method?.toLowerCase()">
                  {{ data.method }}
                </span>
              </div>
            </template>
          </el-tree>
        </div>
      </div>
      
      <template #footer>
        <el-button @click="showAddRequestDialog = false">{{ $t('apiTesting.common.cancel') }}</el-button>
        <el-button type="primary" @click="addSelectedRequests" :loading="addingRequests">
          {{ $t('apiTesting.automation.addSelectedRequests') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 鎵ц缁撴灉瀵硅瘽妗?-->
    <el-dialog
      v-model="showRequestConfigDialog"
      :title="$t('apiTesting.automation.stepConfig')"
      width="900px"
      :close-on-click-modal="false"
    >
      <div v-if="editingSuiteRequest" class="step-config-dialog">
        <div class="step-config-header">
          <div class="step-config-title">{{ editingSuiteRequest.request?.name }}</div>
          <div class="step-config-meta">
            <el-tag :type="getMethodType(editingSuiteRequest.request?.method)" size="small">
              {{ editingSuiteRequest.request?.method }}
            </el-tag>
            <span>{{ editingSuiteRequest.request?.url }}</span>
          </div>
        </div>

        <el-tabs v-model="requestConfigTab">
          <el-tab-pane :label="$t('apiTesting.automation.assertions')" name="assertions">
            <div class="config-list-header">
              <div class="config-list-description">{{ $t('apiTesting.automation.assertionsHelp') }}</div>
              <el-button size="small" type="primary" @click="addAssertion">
                {{ $t('apiTesting.automation.addAssertion') }}
              </el-button>
            </div>

            <div v-if="requestConfigForm.assertions.length === 0" class="config-empty">
              <el-empty :description="$t('apiTesting.automation.noAssertions')" />
            </div>

            <div v-else class="config-card-list">
              <div
                v-for="(assertion, index) in requestConfigForm.assertions"
                :key="`assertion_${index}`"
                class="config-card"
              >
                <div class="config-card-toolbar">
                  <el-input v-model="assertion.name" :placeholder="$t('apiTesting.automation.assertionName')" />
                  <el-button link type="danger" @click="removeAssertion(index)">
                    {{ $t('apiTesting.common.delete') }}
                  </el-button>
                </div>

                <el-row :gutter="12">
                  <el-col :span="8">
                    <el-form-item :label="$t('apiTesting.automation.assertionType')">
                      <el-select v-model="assertion.type">
                        <el-option
                          v-for="option in assertionTypeOptions"
                          :key="option.value"
                          :label="option.label"
                          :value="option.value"
                        />
                      </el-select>
                    </el-form-item>
                  </el-col>

                  <el-col :span="8" v-if="assertion.type === 'json_path'">
                    <el-form-item :label="$t('apiTesting.automation.jsonPath')">
                      <el-input v-model="assertion.json_path" placeholder="$.data.token" />
                    </el-form-item>
                  </el-col>

                  <el-col :span="8" v-if="assertion.type === 'header'">
                    <el-form-item :label="$t('apiTesting.automation.headerName')">
                      <el-input v-model="assertion.header_name" :placeholder="$t('apiTesting.automation.headerName')" />
                    </el-form-item>
                  </el-col>

                  <el-col :span="8">
                    <el-form-item :label="$t('apiTesting.automation.expectedValue')">
                      <el-input v-model="assertion.expected" :placeholder="$t('apiTesting.automation.expectedValue')" />
                    </el-form-item>
                  </el-col>

                  <el-col :span="8" v-if="assertion.type === 'header'">
                    <el-form-item :label="$t('apiTesting.automation.expectedHeaderValue')">
                      <el-input v-model="assertion.expected_value" :placeholder="$t('apiTesting.automation.expectedHeaderValue')" />
                    </el-form-item>
                  </el-col>

                  <!-- JSON Schema 断言 -->
                  <el-col :span="24" v-if="assertion.type === 'json_schema'">
                    <el-form-item :label="$t('apiTesting.automation.assertionTypes.jsonSchema')">
                      <el-input
                        v-model="assertion.expected"
                        type="textarea"
                        :rows="6"
                        :placeholder="$t('apiTesting.interface.jsonSchemaPlaceholder')"
                      />
                    </el-form-item>
                  </el-col>
                </el-row>
              </div>
            </div>
          </el-tab-pane>

          <el-tab-pane :label="$t('apiTesting.automation.extractors')" name="extractors">
            <div class="config-list-header">
              <div class="config-list-description">{{ $t('apiTesting.automation.extractorsHelp') }}</div>
              <el-button size="small" type="primary" @click="addExtractor">
                {{ $t('apiTesting.automation.addExtractor') }}
              </el-button>
            </div>

            <div v-if="requestConfigForm.extractors.length === 0" class="config-empty">
              <el-empty :description="$t('apiTesting.automation.noExtractors')" />
            </div>

            <div v-else class="config-card-list">
              <div
                v-for="(extractor, index) in requestConfigForm.extractors"
                :key="`extractor_${index}`"
                class="config-card"
              >
                <div class="config-card-toolbar">
                  <el-input v-model="extractor.name" :placeholder="$t('apiTesting.automation.extractorName')" />
                  <div class="config-card-actions">
                    <el-switch v-model="extractor.enabled" />
                    <el-button link type="danger" @click="removeExtractor(index)">
                      {{ $t('apiTesting.common.delete') }}
                    </el-button>
                  </div>
                </div>

                <el-row :gutter="12">
                  <el-col :span="6">
                    <el-form-item :label="$t('apiTesting.automation.extractorType')">
                      <el-select v-model="extractor.type">
                        <el-option
                          v-for="option in extractorTypeOptions"
                          :key="option.value"
                          :label="option.label"
                          :value="option.value"
                        />
                      </el-select>
                    </el-form-item>
                  </el-col>

                  <el-col :span="6">
                    <el-form-item :label="$t('apiTesting.automation.extractorSource')">
                      <el-select v-model="extractor.source">
                        <el-option
                          v-for="option in extractorSourceOptions"
                          :key="option.value"
                          :label="option.label"
                          :value="option.value"
                        />
                      </el-select>
                    </el-form-item>
                  </el-col>

                  <el-col :span="6">
                    <el-form-item :label="$t('apiTesting.automation.targetVariable')">
                      <el-input v-model="extractor.target" placeholder="token" />
                    </el-form-item>
                  </el-col>

                  <el-col :span="6">
                    <el-form-item :label="$t('apiTesting.automation.required')">
                      <el-switch v-model="extractor.required" />
                    </el-form-item>
                  </el-col>
                </el-row>

                <el-row :gutter="12">
                  <el-col :span="18">
                    <el-form-item :label="$t('apiTesting.automation.expression')">
                      <el-input v-model="extractor.expression" :placeholder="getExtractorPlaceholder(extractor)" />
                    </el-form-item>
                  </el-col>

                  <el-col :span="6">
                    <el-form-item :label="$t('apiTesting.automation.defaultValue')">
                      <el-input v-model="extractor.default" :placeholder="$t('apiTesting.automation.optional')" />
                    </el-form-item>
                  </el-col>
                </el-row>
              </div>
            </div>
          </el-tab-pane>
        </el-tabs>
      </div>

      <template #footer>
        <el-button @click="showRequestConfigDialog = false">{{ $t('apiTesting.common.cancel') }}</el-button>
        <el-button type="primary" @click="saveRequestConfig" :loading="savingRequestConfig">
          {{ $t('apiTesting.common.save') }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="showExecutionDialog"
      :title="$t('apiTesting.automation.testExecutionResult')"
      width="80%"
      :top="'5vh'"
    >
      <div v-if="currentExecution" class="execution-detail">
        <div class="execution-summary">
          <el-row :gutter="20">
            <el-col :span="6">
              <el-statistic :title="$t('apiTesting.automation.totalRequests')" :value="currentExecution.total_requests" />
            </el-col>
            <el-col :span="6">
              <el-statistic :title="$t('apiTesting.automation.passedCount')" :value="currentExecution.passed_requests" />
            </el-col>
            <el-col :span="6">
              <el-statistic :title="$t('apiTesting.automation.failedCount')" :value="currentExecution.failed_requests" />
            </el-col>
            <el-col :span="6">
              <el-statistic :title="$t('apiTesting.automation.passRate')" :value="getPassRate(currentExecution)" suffix="%" />
            </el-col>
          </el-row>
        </div>

        <div v-if="hasContextSnapshot(currentExecution.context_snapshot)" class="execution-context">
          <h4>{{ tr('apiTesting.automation.contextSnapshot', 'Context Snapshot') }}</h4>
          <pre>{{ formatJson(currentExecution.context_snapshot) }}</pre>
        </div>

        <div class="execution-results">
          <h4>{{ $t('apiTesting.automation.detailedResults') }}</h4>
          <el-table :data="formatExecutionResults(currentExecution.results)">
            <el-table-column prop="name" :label="$t('apiTesting.automation.requestName')" min-width="200" />
            <el-table-column prop="method" :label="$t('apiTesting.automation.method')" width="80">
              <template #default="scope">
                <el-tag :type="getMethodType(scope.row.method)" size="small">
                  {{ scope.row.method }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="status" :label="$t('apiTesting.automation.result')" width="100">
              <template #default="scope">
                <el-tag :type="scope.row.passed ? 'success' : 'danger'" size="small">
                  {{ scope.row.passed ? $t('apiTesting.automation.status.passed') : $t('apiTesting.automation.status.failed') }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="status_code" :label="$t('apiTesting.automation.statusCode')" width="100" />
            <el-table-column prop="response_time" :label="$t('apiTesting.automation.responseTime')" width="120">
              <template #default="scope">
                {{ scope.row.response_time?.toFixed(0) }}ms
              </template>
            </el-table-column>
            <el-table-column :label="tr('apiTesting.automation.extractedVariables', 'Extracted Variables')" min-width="220">
              <template #default="scope">
                <div v-if="hasData(scope.row.extracted_variables)" class="result-json">
                  <pre>{{ formatJson(scope.row.extracted_variables) }}</pre>
                </div>
                <span v-else>-</span>
              </template>
            </el-table-column>
            <el-table-column prop="error" :label="$t('apiTesting.automation.errorMessage')" min-width="200" show-overflow-tooltip />
          </el-table>
        </div>
      </div>

      <template #footer>
        <el-button @click="showExecutionDialog = false">{{ $t('apiTesting.common.close') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, computed, nextTick } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useI18n } from 'vue-i18n'
import {
  Plus, Refresh, MoreFilled, VideoPlay, Edit,
  Folder, Document
} from '@element-plus/icons-vue'
import api from '@/utils/api'
import { formatSensitiveJson, formatSensitiveUrl } from '@/utils/apiTestingSecurity'
import dayjs from 'dayjs'
import ProjectOptions from '@/components/ProjectOptions.vue'

const { t } = useI18n()
const tr = (key, fallback) => {
  const value = t(key)
  return value === key ? fallback : value
}

const projects = ref([])
const selectedProject = ref(null)
const testSuites = ref([])
const selectedSuite = ref(null)
const executions = ref([])
const environments = ref([])
const requestTree = ref([])
const running = ref(false)
const syncingSuite = ref(false)
const executionsLoading = ref(false)
const showCreateSuiteDialog = ref(false)
const showAddRequestDialog = ref(false)
const showExecutionDialog = ref(false)
const showRequestConfigDialog = ref(false)
const editingSuite = ref(null)
const editingSuiteRequest = ref(null)
const submittingSuite = ref(false)
const addingRequests = ref(false)
const savingRequestConfig = ref(false)
const currentExecution = ref(null)
const suiteFormRef = ref()
const requestTreeRef = ref()
const requestConfigTab = ref('assertions')

const suiteForm = reactive({
  name: '',
  description: '',
  project: null,
  environment: null,
  continue_on_failure: false
})

const requestConfigForm = reactive({
  assertions: [],
  extractors: []
})

const suiteRules = computed(() => ({
  name: [{ required: true, message: t('apiTesting.automation.inputSuiteName'), trigger: 'blur' }],
  project: [{ required: true, message: t('apiTesting.automation.selectProject'), trigger: 'change' }]
}))

const requestTreeProps = {
  children: 'children',
  label: 'name'
}

const assertionTypeOptions = computed(() => ([
  { value: 'status_code', label: t('apiTesting.automation.assertionTypes.statusCode') },
  { value: 'contains', label: t('apiTesting.automation.assertionTypes.contains') },
  { value: 'json_path', label: t('apiTesting.automation.assertionTypes.jsonPath') },
  { value: 'header', label: t('apiTesting.automation.assertionTypes.header') },
  { value: 'equals', label: t('apiTesting.automation.assertionTypes.equals') },
  { value: 'response_time', label: t('apiTesting.automation.assertionTypes.responseTime') },
  { value: 'json_schema', label: t('apiTesting.automation.assertionTypes.jsonSchema') }
]))

const extractorTypeOptions = computed(() => ([
  { value: 'json_path', label: t('apiTesting.automation.extractorTypes.jsonPath') },
  { value: 'header', label: t('apiTesting.automation.extractorTypes.header') },
  { value: 'status_code', label: t('apiTesting.automation.extractorTypes.statusCode') },
  { value: 'regex', label: t('apiTesting.automation.extractorTypes.regex') }
]))

const extractorSourceOptions = computed(() => ([
  { value: 'body_json', label: t('apiTesting.automation.extractorSources.bodyJson') },
  { value: 'body_text', label: t('apiTesting.automation.extractorSources.bodyText') },
  { value: 'header', label: t('apiTesting.automation.extractorSources.header') },
  { value: 'status_code', label: t('apiTesting.automation.extractorSources.statusCode') }
]))

const httpProjects = computed(() => {
  return projects.value.filter(project => project.project_type !== 'WEBSOCKET')
})

const getMethodType = (method) => {
  const typeMap = {
    'GET': 'success',
    'POST': 'primary',
    'PUT': 'warning', 
    'DELETE': 'danger',
    'PATCH': 'info'
  }
  return typeMap[method] || 'info'
}

const getStatusType = (status) => {
  const typeMap = {
    'PENDING': 'info',
    'RUNNING': 'warning',
    'COMPLETED': 'success',
    'FAILED': 'danger',
    'CANCELLED': 'info'
  }
  return typeMap[status] || 'info'
}

const getStatusText = (status) => {
  const statusKey = {
    'PENDING': 'pending',
    'RUNNING': 'running',
    'COMPLETED': 'completed',
    'FAILED': 'failed',
    'CANCELLED': 'cancelled'
  }[status]
  return statusKey ? t(`apiTesting.automation.status.${statusKey}`) : status
}

const formatDate = (dateString) => {
  return dayjs(dateString).format('YYYY-MM-DD HH:mm:ss')
}

const getExecutionTime = (execution) => {
  if (!execution.start_time || !execution.end_time) return '-'
  const start = dayjs(execution.start_time)
  const end = dayjs(execution.end_time)
  return `${end.diff(start, 'second')}s`
}

const getAverageExecutionTime = (execution) => {
  if (!execution.results || !Array.isArray(execution.results) || execution.results.length === 0) {
    return '-'
  }
  
  // 计算所有请求的平均响应时间
  const totalResponseTime = execution.results.reduce((sum, result) => sum + (result.response_time || 0), 0)
  const averageTime = totalResponseTime / execution.results.length
  
  if (averageTime < 1000) {
    return `${Math.round(averageTime)}ms`
  } else {
    return `${(averageTime / 1000).toFixed(1)}s`
  }
}

const getPassRate = (execution) => {
  if (execution.total_requests === 0) return 0
  return ((execution.passed_requests / execution.total_requests) * 100).toFixed(1)
}

const getEnvironmentName = (environmentId) => {
  if (!environmentId) return t('apiTesting.automation.noEnvironment')
  const env = environments.value.find(e => e.id === environmentId)
  return env ? env.name : t('apiTesting.automation.noEnvironment')
}

const loadProjects = async () => {
  try {
    const response = await api.get('/projects/')
    projects.value = response.data.results || response.data

    // 杩囨护鍑篐TTP椤圭洰
    const httpProjects = projects.value.filter(project => project.project_type !== 'WEBSOCKET')

    if (httpProjects.length > 0 && !selectedProject.value) {
      selectedProject.value = httpProjects[0].id
      await onProjectChange()
    } else if (httpProjects.length === 0) {
      // 如果没有HTTP项目，清空选择
      selectedProject.value = null
    }
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.loadProjects'))
  }
}

const loadTestSuites = async () => {
  if (!selectedProject.value) return

  try {
    const response = await api.get('/api-testing/test-suites/', {
      params: { project: selectedProject.value }
    })
    testSuites.value = response.data.results || response.data
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.loadTestSuites'))
  }
}

const loadEnvironments = async () => {
  try {
    // 获取全局环境 + 当前项目环境
    const response = await api.get('/api-testing/environments/')
    const allEnvironments = response.data.results || response.data

    // 过滤当前项目相关或全局环境
    environments.value = allEnvironments.filter(env =>
      env.scope === 'GLOBAL' ||
      (env.scope === 'LOCAL' && (!selectedProject.value || env.project === selectedProject.value))
    )
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.loadEnvironments'))
  }
}

// 拉取当前项目下的全部接口请求（用于按集合构建树）
// 原实现请求 /api-testing/requests/ 不带任何参数，会被全局分页截断在第 1 页，
// 且跨项目混入无关请求。这里显式带 project 过滤并循环翻页。
const fetchAllRequests = async () => {
  const all = []
  const pageSize = 200
  let page = 1
  let hasMore = true

  while (hasMore) {
    const response = await api.get('/api-testing/requests/', {
      params: {
        project: selectedProject.value,
        page,
        page_size: pageSize
      }
    })
    const results = response.data.results || []
    all.push(...results)

    const total = response.data.count ?? all.length
    hasMore = results.length > 0 && all.length < total
    page += 1
  }

  return all
}

const loadRequestTree = async () => {
  if (!selectedProject.value) return

  try {
    // 加载集合
    const collectionsRes = await api.get('/api-testing/collections/', {
      params: { project: selectedProject.value }
    })
    const collections = collectionsRes.data.results || collectionsRes.data

    // 加载请求（按项目过滤 + 翻页取全量）
    const requests = await fetchAllRequests()

    // 构建树形结构
    requestTree.value = buildRequestTree(collections, requests)
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.loadRequestTree'))
  }
}

const buildRequestTree = (collections, requests) => {
  const map = {}
  const roots = []
  
  // 创建集合节点
  collections.forEach(collection => {
    map[collection.id] = {
      ...collection,
      type: 'collection',
      children: []
    }
  })
  
  // 构建集合层级关系
  collections.forEach(collection => {
    if (collection.parent && map[collection.parent]) {
      map[collection.parent].children.push(map[collection.id])
    } else {
      roots.push(map[collection.id])
    }
  })
  
  // 添加请求到对应集�?
  requests.forEach(request => {
    if (map[request.collection]) {
      map[request.collection].children.push({
        ...request,
        type: 'request',
        id: `request_${request.id}`
      })
    }
  })
  
  return roots
}

const loadExecutions = async () => {
  if (!selectedSuite.value) return

  executionsLoading.value = true
  try {
    const response = await api.get('/api-testing/test-executions/', {
      params: { test_suite: selectedSuite.value.id }
    })
    executions.value = response.data.results || response.data
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.loadExecutionHistory'))
  } finally {
    executionsLoading.value = false
  }
}

const onProjectChange = async () => {
  // 检查选中的项目是否为HTTP项目
  const selectedProjectData = projects.value.find(p => p.id === selectedProject.value)
  if (selectedProjectData && selectedProjectData.project_type === 'WEBSOCKET') {
    ElMessage.warning(t('apiTesting.messages.warning.websocketNotSupported'))
    // 重置为第一个HTTP项目或清空选择
    const httpProjects = projects.value.filter(project => project.project_type !== 'WEBSOCKET')
    if (httpProjects.length > 0) {
      selectedProject.value = httpProjects[0].id
    } else {
      selectedProject.value = null
    }
    return
  }

  selectedSuite.value = null
  await Promise.all([
    loadTestSuites(),
    loadEnvironments(),
    loadRequestTree()
  ])
}

const selectSuite = (suite) => {
  selectedSuite.value = suite
  loadExecutions()
}

const handleSuiteAction = async ({ action, suite }) => {
  switch (action) {
    case 'run':
      await runTestSuite(suite)
      break
    case 'edit':
      editSuite(suite)
      break
    case 'duplicate':
      await duplicateSuite(suite)
      break
    case 'delete':
      await deleteSuite(suite)
      break
  }
}

const runTestSuite = async (suite) => {
  running.value = true
  try {
    const response = await api.post(`/api-testing/test-suites/${suite.id}/execute/`)
    currentExecution.value = response.data
    showExecutionDialog.value = true
    await loadExecutions()
    ElMessage.success(t('apiTesting.messages.success.suiteExecuted'))
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.executeSuite'))
  } finally {
    running.value = false
  }
}

const syncCurrentSuite = async () => {
  if (!selectedSuite.value) return

  syncingSuite.value = true
  try {
    const response = await api.post(`/api-testing/test-suites/${selectedSuite.value.id}/sync-from-requests/`)
    const updatedSuite = response.data

    selectedSuite.value = { ...updatedSuite }

    const index = testSuites.value.findIndex(suite => suite.id === updatedSuite.id)
    if (index !== -1) {
      testSuites.value[index] = { ...updatedSuite }
    }

    ElMessage.success(tr('apiTesting.messages.success.syncSuccess', '同步成功'))
  } catch (error) {
    ElMessage.error(tr('apiTesting.messages.error.syncFailed', '同步失败'))
  } finally {
    syncingSuite.value = false
  }
}

const editSuite = (suite) => {
  editingSuite.value = suite
  suiteForm.name = suite.name
  suiteForm.description = suite.description
  suiteForm.project = suite.project
  // 修复：environment字段直接是ID，不需�?.id
  suiteForm.environment = suite.environment || null
  suiteForm.continue_on_failure = !!suite.continue_on_failure
  showCreateSuiteDialog.value = true
}

const duplicateSuite = async (suite) => {
  try {
    const newSuite = {
      name: `${suite.name} - ${t('apiTesting.common.copyText')}`,
      description: suite.description,
      project: suite.project,
      environment: suite.environment || null,
      continue_on_failure: !!suite.continue_on_failure
    }
    await api.post('/api-testing/test-suites/', newSuite)
    ElMessage.success(t('apiTesting.messages.success.copy'))
    await loadTestSuites()
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.copyFailed'))
  }
}

const deleteSuite = async (suite) => {
  try {
    await ElMessageBox.confirm(
      t('apiTesting.automation.confirmDeleteSuite', { name: suite.name }),
      t('apiTesting.messages.confirm.deleteTitle'),
      {
        confirmButtonText: t('apiTesting.common.confirm'),
        cancelButtonText: t('apiTesting.common.cancel'),
        type: 'warning'
      }
    )

    await api.delete(`/api-testing/test-suites/${suite.id}/`)
    ElMessage.success(t('apiTesting.messages.success.delete'))

    if (selectedSuite.value?.id === suite.id) {
      selectedSuite.value = null
    }
    await loadTestSuites()
  } catch (error) {
    if (error !== 'cancel') {
      ElMessage.error(t('apiTesting.messages.error.deleteFailed'))
    }
  }
}

const submitSuiteForm = async () => {
  if (!suiteFormRef.value) return

  const valid = await suiteFormRef.value.validate().catch(() => false)
  if (!valid) return

  submittingSuite.value = true
  try {
    if (editingSuite.value) {
      await api.put(`/api-testing/test-suites/${editingSuite.value.id}/`, suiteForm)
      ElMessage.success(t('apiTesting.messages.success.suiteUpdated'))
    } else {
      await api.post('/api-testing/test-suites/', suiteForm)
      ElMessage.success(t('apiTesting.messages.success.suiteCreated'))
    }

    showCreateSuiteDialog.value = false
    await loadTestSuites()
  } catch (error) {
    ElMessage.error(editingSuite.value ? t('apiTesting.messages.error.updateFailed') : t('apiTesting.messages.error.createFailed'))
  } finally {
    submittingSuite.value = false
  }
}

const resetSuiteForm = () => {
  editingSuite.value = null
  Object.assign(suiteForm, {
    name: '',
    description: '',
    project: selectedProject.value,
    environment: null,
    continue_on_failure: false
  })
  suiteFormRef.value?.resetFields()
}

const showAddRequest = async () => {
  await loadRequestTree()
  showAddRequestDialog.value = true

  nextTick(() => {
    setTimeout(() => {
      if (requestTreeRef.value && selectedSuite.value) {
        const existingRequestIds = selectedSuite.value.suite_requests?.map(sr =>
          `request_${sr.request.id}`
        ) || []
        requestTreeRef.value.setCheckedKeys(existingRequestIds, false)
      }
    }, 200)
  })
}

const onRequestCheck = () => {
  // 请求选择变化处理
}

const addSelectedRequests = async () => {
  const checkedNodes = requestTreeRef.value.getCheckedNodes()
  const requestIds = checkedNodes
    .filter(node => node.type === 'request')
    .map(node => node.id.replace('request_', ''))

  if (requestIds.length === 0) {
    ElMessage.warning(t('apiTesting.messages.warning.selectAtLeastOneRequest'))
    return
  }

  addingRequests.value = true
  try {
    // 这里需要调用添加请求到套件的API
    await api.post(`/api-testing/test-suites/${selectedSuite.value.id}/add-requests/`, {
      request_ids: requestIds
    })

    ElMessage.success(t('apiTesting.messages.success.addSuccess'))
    showAddRequestDialog.value = false
    // 重新加载当前测试套件详情
    await reloadCurrentSuite()
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.addFailed'))
  } finally {
    addingRequests.value = false
  }
}

const updateRequestEnabled = async (suiteRequest) => {
  try {
    await api.patch(`/api-testing/test-suite-requests/${suiteRequest.id}/`, {
      enabled: suiteRequest.enabled
    })
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.updateFailed'))
    suiteRequest.enabled = !suiteRequest.enabled
  }
}

const editAssertions = (suiteRequest) => {
  editingSuiteRequest.value = suiteRequest
  requestConfigTab.value = 'assertions'
  requestConfigForm.assertions = cloneJson(suiteRequest.assertions || [])
  requestConfigForm.extractors = cloneJson(suiteRequest.extractors || [])
  showRequestConfigDialog.value = true
}

const addAssertion = () => {
  requestConfigForm.assertions.push(createDefaultAssertion())
}

const removeAssertion = (index) => {
  requestConfigForm.assertions.splice(index, 1)
}

const addExtractor = () => {
  requestConfigForm.extractors.push(createDefaultExtractor())
}

const removeExtractor = (index) => {
  requestConfigForm.extractors.splice(index, 1)
}

const createDefaultAssertion = () => ({
  name: `${t('apiTesting.automation.assertion')} ${requestConfigForm.assertions.length + 1}`,
  type: 'status_code',
  expected: 200
})

const createDefaultExtractor = () => ({
  name: `${t('apiTesting.automation.extractor')} ${requestConfigForm.extractors.length + 1}`,
  enabled: true,
  source: 'body_json',
  type: 'json_path',
  expression: '$.data.token',
  target: '',
  required: false,
  default: ''
})

const normalizeAssertion = (assertion) => {
  const normalized = cloneJson(assertion)
  if (normalized.type === 'header') {
    normalized.expected_value = normalized.expected_value ?? normalized.expected ?? ''
    delete normalized.expected
  } else if (normalized.type === 'status_code' || normalized.type === 'response_time') {
    normalized.expected = Number(normalized.expected)
  } else {
    normalized.expected = normalized.expected ?? ''
  }
  return normalized
}

const normalizeExtractor = (extractor) => {
  const normalized = cloneJson(extractor)
  if (normalized.default === '') {
    normalized.default = null
  }
  return normalized
}

const saveRequestConfig = async () => {
  if (!editingSuiteRequest.value) return

  savingRequestConfig.value = true
  try {
    await api.patch(`/api-testing/test-suite-requests/${editingSuiteRequest.value.id}/`, {
      assertions: requestConfigForm.assertions.map(normalizeAssertion),
      extractors: requestConfigForm.extractors.map(normalizeExtractor)
    })
    ElMessage.success(t('apiTesting.messages.success.updateSuccess'))
    showRequestConfigDialog.value = false
    await reloadCurrentSuite()
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.updateFailed'))
  } finally {
    savingRequestConfig.value = false
  }
}

const removeRequest = async (suiteRequest) => {
  try {
    await ElMessageBox.confirm(t('apiTesting.automation.confirmRemoveRequest'), t('apiTesting.automation.confirmRemove'), {
      confirmButtonText: t('apiTesting.common.confirm'),
      cancelButtonText: t('apiTesting.common.cancel'),
      type: 'warning'
    })

    await api.delete(`/api-testing/test-suite-requests/${suiteRequest.id}/`)
    ElMessage.success(t('apiTesting.messages.success.removeSuccess'))
    // 重新加载当前测试套件详情
    await reloadCurrentSuite()
  } catch (error) {
    if (error !== 'cancel') {
      ElMessage.error(t('apiTesting.messages.error.removeFailed'))
    }
  }
}

const reloadCurrentSuite = async () => {
  if (!selectedSuite.value) return

  try {
    const response = await api.get(`/api-testing/test-suites/${selectedSuite.value.id}/`)
    const updatedSuite = response.data
    selectedSuite.value = { ...updatedSuite }

    // 同时更新测试套件列表中对应的套件
    const index = testSuites.value.findIndex(suite => suite.id === updatedSuite.id)
    if (index !== -1) {
      testSuites.value[index] = { ...updatedSuite }
    }
  } catch (error) {
    ElMessage.error(t('apiTesting.messages.error.refreshSuiteFailed'))
  }
}

const viewExecutionDetail = (execution) => {
  currentExecution.value = execution
  showExecutionDialog.value = true
}

const formatExecutionResults = (results) => {
  if (!results || !Array.isArray(results)) return []
  return results
}

const cloneJson = (value) => JSON.parse(JSON.stringify(value))

const formatJson = (value) => {
  if (!value) return ''
  return formatSensitiveJson(value)
}

const formatRequestUrl = (url) => formatSensitiveUrl(url)

const hasData = (value) => {
  if (!value) return false
  if (Array.isArray(value)) return value.length > 0
  if (typeof value === 'object') return Object.keys(value).length > 0
  return true
}

const hasContextSnapshot = (snapshot) => {
  if (!snapshot || typeof snapshot !== 'object') return false
  return ['env', 'runtime', 'step'].some(key => hasData(snapshot[key]))
}

const getExtractorPlaceholder = (extractor) => {
  const type = extractor?.type
  if (type === 'header') return 'Set-Cookie'
  if (type === 'status_code') return 'status_code'
  if (type === 'regex') return 'token=([^;]+)'
  return '$.data.token'
}

onMounted(() => {
  loadProjects()
})
</script>

<style scoped>
.automation-testing {
  padding: 20px;
  height: 100%;
  display: flex;
  flex-direction: column;
}

.header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 20px;
}

.header h3 {
  margin: 0;
  color: #303133;
}

.content-layout {
  display: flex;
  flex: 1;
  gap: 20px;
  overflow: hidden;
}

.sidebar {
  width: 300px;
  display: flex;
  flex-direction: column;
  gap: 15px;
}

.project-selector {
  background: white;
  padding: 15px;
  border-radius: 6px;
  border: 1px solid #e4e7ed;
}

.suite-list {
  background: white;
  border-radius: 6px;
  border: 1px solid #e4e7ed;
  overflow: hidden;
}

.list-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 15px;
  background: #f5f7fa;
  border-bottom: 1px solid #e4e7ed;
  font-weight: 500;
}

.suite-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 15px;
  border-bottom: 1px solid #f5f7fa;
  cursor: pointer;
  transition: background-color 0.3s;
}

.suite-item:hover {
  background: #f5f7fa;
}

.suite-item.active {
  background: #e1f3d8;
  border-color: #67c23a;
}

.suite-info {
  flex: 1;
}

.suite-name {
  font-weight: 500;
  margin-bottom: 4px;
}

.suite-meta {
  font-size: 12px;
  color: #909399;
}

.main-content {
  flex: 1;
  background: white;
  border-radius: 6px;
  border: 1px solid #e4e7ed;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.empty-state {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
}

.suite-detail {
  flex: 1;
  padding: 20px;
  overflow: auto;
}

.suite-header {
  margin-bottom: 30px;
}

.suite-title {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}

.suite-title h4 {
  margin: 0;
  color: #303133;
}

.suite-actions {
  display: flex;
  gap: 10px;
}

.suite-description {
  color: #606266;
  margin-bottom: 10px;
}

.suite-meta {
  display: flex;
  gap: 15px;
  align-items: center;
}

.meta-text {
  font-size: 12px;
  color: #909399;
}

.requests-section,
.executions-section {
  margin-bottom: 30px;
}

.step-config-dialog {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.step-config-header {
  padding: 12px 16px;
  border: 1px solid #ebeef5;
  border-radius: 8px;
  background: #f8fafc;
}

.step-config-title {
  font-size: 16px;
  font-weight: 600;
  color: #303133;
}

.step-config-meta {
  margin-top: 8px;
  display: flex;
  align-items: center;
  gap: 12px;
  color: #606266;
  font-size: 13px;
  word-break: break-all;
}

.config-list-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
}

.config-list-description {
  color: #606266;
  font-size: 13px;
}

.config-card-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.config-card {
  padding: 16px;
  border: 1px solid #ebeef5;
  border-radius: 8px;
  background: #fff;
}

.config-card-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}

.config-card-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.config-empty {
  padding: 24px 0;
}

.execution-context {
  margin-bottom: 20px;
}

.execution-context h4 {
  margin: 0 0 12px;
}

.execution-context pre,
.result-json pre {
  margin: 0;
  padding: 12px;
  border-radius: 8px;
  background: #0f172a;
  color: #e2e8f0;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
}
.section-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 15px;
}

.section-header h5 {
  margin: 0;
  color: #303133;
  font-size: 16px;
}

.add-request-content {
  max-height: 400px;
  overflow-y: auto;
}

.request-tree-node {
  display: flex;
  align-items: center;
  gap: 5px;
  flex: 1;
}

.method-tag {
  font-size: 10px;
  padding: 1px 4px;
  border-radius: 2px;
  color: white;
  font-weight: bold;
  margin-left: auto;
}

.method-tag.get { background: #67c23a; }
.method-tag.post { background: #409eff; }
.method-tag.put { background: #e6a23c; }
.method-tag.delete { background: #f56c6c; }
.method-tag.patch { background: #909399; }

.execution-detail {
  max-height: 70vh;
  overflow-y: auto;
}

.execution-summary {
  margin-bottom: 30px;
  padding: 20px;
  background: #f8f9fa;
  border-radius: 6px;
}

.execution-results h4 {
  margin: 0 0 15px 0;
  color: #303133;
}
</style>
















