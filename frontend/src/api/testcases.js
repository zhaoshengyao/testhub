import api from '@/utils/api'

/**
 * 测试用例导入预览：上传文件 -> 解析 -> 返回预览数据
 * @param {File} file - 上传的 xlsx/csv 文件
 * @param {Object} [fieldMapping] - 自定义表头映射（可选）
 * @returns {Promise} { total, valid, invalid, preview, errors }
 */
export function importPreview(file, fieldMapping = null) {
  const formData = new FormData()
  formData.append('file', file)
  if (fieldMapping) {
    formData.append('field_mapping', JSON.stringify(fieldMapping))
  }
  return api.post('/testcases/import-preview/', formData, {
    headers: { 'Content-Type': 'multipart/form-data' }
  })
}

/**
 * 测试用例批量导入：将预览确认的数据写入数据库
 * @param {number} projectId - 目标项目 ID
 * @param {string} importMode - 导入模式: 'add' | 'skip_existing'
 * @param {Array} data - 预览后的数据列表
 * @returns {Promise} { success, created, skipped, failed, errors }
 */
export function importBatch(projectId, importMode = 'add', data = null) {
  const payload = {
    project_id: projectId,
    import_mode: importMode,
  }
  if (data) {
    payload.data = data
  }
  return api.post('/testcases/import-batch/', payload)
}
