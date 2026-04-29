import api from './request'

export function createPaper(title = '') {
  return api.post('/papers', { title })
}

export function listPapers(status) {
  return api.get('/papers', { params: status ? { status } : {} })
}

export function getPaper(paperId) {
  return api.get(`/papers/${paperId}`)
}

export function updatePaper(paperId, data) {
  return api.put(`/papers/${paperId}`, data)
}

export function deletePaper(paperId) {
  return api.delete(`/papers/${paperId}`)
}

export function createQuestion(paperId, data) {
  return api.post(`/papers/${paperId}/questions`, data)
}

export function updateQuestion(paperId, questionId, data) {
  return api.put(`/papers/${paperId}/questions/${questionId}`, data)
}

export function deleteQuestion(paperId, questionId) {
  return api.delete(`/papers/${paperId}/questions/${questionId}`)
}

export function reorderQuestions(paperId, ordering) {
  return api.put(`/papers/${paperId}/questions/reorder`, { ordering })
}

export function confirmPaper(paperId) {
  return api.post(`/papers/${paperId}/confirm`)
}

export function distributePaper(paperId, graderIds, papersZipFile, seatsConfig) {
  const formData = new FormData()
  formData.append('papers_zip', papersZipFile)
  formData.append('grader_ids', JSON.stringify(graderIds))
  if (seatsConfig) {
    formData.append('seats_config', JSON.stringify(seatsConfig))
  }
  return api.post(`/papers/${paperId}/distribute`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}

export function getGradingOverview(paperId) {
  return api.get(`/papers/${paperId}/grading`)
}

export function getPaperResults(paperId) {
  return api.get(`/papers/${paperId}/results`)
}

export function overrideScore(taskId, newScore, reason = '') {
  return api.put(`/grading/tasks/${taskId}/override-score`, { new_score: newScore, reason })
}

export function addAnnotation(taskId, annotation) {
  return api.post(`/grading/tasks/${taskId}/annotations`, { annotation })
}

export function getAnnotations(taskId) {
  return api.get(`/grading/tasks/${taskId}/annotations`)
}
