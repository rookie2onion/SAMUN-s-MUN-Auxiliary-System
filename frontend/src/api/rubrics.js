import api from './request'

export function getRubric(questionId) {
  return api.get(`/questions/${questionId}/rubric`)
}

export function updateRubric(questionId, scoringPoints, discourseWeight) {
  return api.put(`/questions/${questionId}/rubric`, {
    scoring_points: scoringPoints,
    discourse_weight: discourseWeight,
  })
}

export function recompileRubric(questionId) {
  return api.post(`/questions/${questionId}/rubric/recompile`)
}

export function getRubricStreamUrl(questionId) {
  return `/api/questions/${questionId}/rubric/stream`
}
