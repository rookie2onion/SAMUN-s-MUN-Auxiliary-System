import { defineStore } from 'pinia'
import { ref, reactive } from 'vue'
import * as rubricsApi from '@/api/rubrics'

export const useRubricStore = defineStore('rubric', () => {
  // rubricStatuses: { questionId: 'compiling'|'ready'|'confirmed'|'failed' }
  const rubricStatuses = reactive({})
  // rubricData: { questionId: { scoring_points: [...], discourse_weight: ... } }
  const rubricData = reactive({})
  const rubricErrors = reactive({})

  function setStatus(questionId, status) {
    rubricStatuses[questionId] = status
  }

  function isLoading(questionId) {
    return rubricStatuses[questionId] === 'compiling' || rubricStatuses[questionId] === 'pending'
  }

  function isReady(questionId) {
    return rubricStatuses[questionId] === 'ready' || rubricStatuses[questionId] === 'confirmed'
  }

  function isFailed(questionId) {
    return rubricStatuses[questionId] === 'failed'
  }

  async function fetchRubric(questionId) {
    try {
      const { data } = await rubricsApi.getRubric(questionId)
      rubricStatuses[questionId] = data.rubric_status
      if (data.rubric) {
        rubricData[questionId] = data.rubric
      }
      if (data.rubric_error) {
        rubricErrors[questionId] = data.rubric_error
      }
      return data
    } catch (e) {
      rubricErrors[questionId] = e.response?.data?.detail || '获取评分标准失败'
      return null
    }
  }

  async function saveRubric(questionId, scoringPoints, discourseWeight) {
    try {
      const { data } = await rubricsApi.updateRubric(questionId, scoringPoints, discourseWeight)
      rubricStatuses[questionId] = data.rubric_status
      rubricData[questionId] = {
        ...(rubricData[questionId] || {}),
        scoring_points: scoringPoints,
        discourse_weight: discourseWeight,
      }
      return true
    } catch (e) {
      rubricErrors[questionId] = e.response?.data?.detail || '保存评分标准失败'
      return false
    }
  }

  async function recompileRubric(questionId) {
    try {
      await rubricsApi.recompileRubric(questionId)
      rubricStatuses[questionId] = 'compiling'
      delete rubricErrors[questionId]
      return true
    } catch (e) {
      rubricErrors[questionId] = e.response?.data?.detail || '重新编译失败'
      return false
    }
  }

  // SSE streaming for real-time compilation progress
  function connectRubricStream(questionId, callbacks) {
    const url = rubricsApi.getRubricStreamUrl(questionId)
    const es = new EventSource(url)

    es.addEventListener('message', (e) => {
      if (!e.data) return
      try {
        const payload = JSON.parse(e.data)
        if (callbacks?.onEvent) callbacks.onEvent(payload)

        if (payload.type === 'token') {
          if (callbacks?.onToken) callbacks.onToken(payload.content)
        } else if (payload.type === 'status') {
          rubricStatuses[questionId] = payload.status
          if (callbacks?.onStatus) callbacks.onStatus(payload.status)
        } else if (payload.type === 'done') {
          rubricStatuses[questionId] = payload.rubric_status || 'ready'
          if (payload.rubric) {
            rubricData[questionId] = payload.rubric
          }
          es.close()
          if (callbacks?.onDone) callbacks.onDone(payload)
        } else if (payload.type === 'error') {
          rubricStatuses[questionId] = 'failed'
          rubricErrors[questionId] = payload.message
          es.close()
          if (callbacks?.onError) callbacks.onError(payload.message)
        }
      } catch (_) {
        // Keepalive or unparseable line
      }
    })

    es.onerror = () => {
      es.close()
    }

    return es
  }

  return {
    rubricStatuses, rubricData, rubricErrors,
    setStatus, isLoading, isReady, isFailed,
    fetchRubric, saveRubric, recompileRubric,
    connectRubricStream,
  }
})
