import api from '@/utils/api'

// 缺陷 CRUD
export const getDefects = (params) => api.get('/defects/defects/', { params })
export const getDefect = (id) => api.get(`/defects/defects/${id}/`)
export const createDefect = (data) => api.post('/defects/defects/', data)
export const updateDefect = (id, data) => api.put(`/defects/defects/${id}/`, data)
export const patchDefect = (id, data) => api.patch(`/defects/defects/${id}/`, data)
export const deleteDefect = (id) => api.delete(`/defects/defects/${id}/`)

// 自定义 action
export const assignDefect = (id, assigneeId) => api.post(`/defects/defects/${id}/assign/`, { assignee_id: assigneeId })
export const changeDefectStatus = (id, status, comment = '') => api.post(`/defects/defects/${id}/change_status/`, { status, comment })
export const getMyDefects = (params) => api.get('/defects/defects/my_defects/', { params })
export const getAssignedToMe = (params) => api.get('/defects/defects/assigned_to_me/', { params })
export const getDefectStatistics = (params) => api.get('/defects/defects/statistics/', { params })
export const batchDeleteDefects = (ids) => api.post('/defects/defects/batch_delete/', { ids })
export const getDefectHistory = (id) => api.get(`/defects/defects/${id}/history/`)

// 评论
export const getDefectComments = (defectId) => api.get('/defects/defect-comments/', { params: { defect: defectId } })
export const createDefectComment = (data) => api.post('/defects/defect-comments/', data)
export const deleteDefectComment = (id) => api.delete(`/defects/defect-comments/${id}/`)
