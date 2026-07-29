import api from '@/utils/api'

// 变量组 API
export function getVariableGroups(params) {
  return api.get('/variables/variable-groups/', { params })
}

export function getVariableGroup(id) {
  return api.get(`/variables/variable-groups/${id}/`)
}

export function createVariableGroup(data) {
  return api.post('/variables/variable-groups/', data)
}

export function updateVariableGroup(id, data) {
  return api.patch(`/variables/variable-groups/${id}/`, data)
}

export function deleteVariableGroup(id) {
  return api.delete(`/variables/variable-groups/${id}/`)
}

// 变量 API
export function getVariables(params) {
  return api.get('/variables/variables/', { params })
}

export function getVariable(id) {
  return api.get(`/variables/variables/${id}/`)
}

export function createVariable(data) {
  return api.post('/variables/variables/', data)
}

export function updateVariable(id, data) {
  return api.patch(`/variables/variables/${id}/`, data)
}

export function deleteVariable(id) {
  return api.delete(`/variables/variables/${id}/`)
}

export function toggleVariableActive(id) {
  return api.post(`/variables/variables/${id}/toggle-active/`)
}

export function bulkUpdateVariables(data) {
  return api.post('/variables/variables/bulk-update/', data)
}

export function resolveVariables(params) {
  return api.get('/variables/variables/resolve/', { params })
}
