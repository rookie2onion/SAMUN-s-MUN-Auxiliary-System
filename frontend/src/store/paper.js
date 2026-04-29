import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import * as papersApi from '@/api/papers'

export const usePaperStore = defineStore('paper', () => {
  const papers = ref([])
  const currentPaper = ref(null)
  const questions = ref([])
  const loading = ref(false)
  const error = ref(null)
  const saving = ref(false)

  const draftPapers = computed(() => papers.value.filter(p => p.status === 'draft'))
  const activePapers = computed(() => papers.value.filter(p => p.status !== 'completed'))

  const currentStatus = computed(() => currentPaper.value?.status || 'draft')
  const questionCount = computed(() => questions.value.length)
  const allRubricsReady = computed(() =>
    questions.value.length > 0 &&
    questions.value.every(q => q.rubric_status === 'ready' || q.rubric_status === 'confirmed')
  )

  // Paper CRUD
  async function fetchPapers(status) {
    try {
      const { data } = await papersApi.listPapers(status)
      papers.value = data.papers || []
    } catch (e) {
      error.value = e.response?.data?.detail || '获取试卷列表失败'
    }
  }

  async function createPaper(title) {
    try {
      const { data } = await papersApi.createPaper(title)
      await fetchPapers()
      return data.paper_id
    } catch (e) {
      error.value = e.response?.data?.detail || '创建试卷失败'
      return null
    }
  }

  async function fetchPaper(paperId) {
    loading.value = true
    try {
      const { data } = await papersApi.getPaper(paperId)
      currentPaper.value = data
      questions.value = data.questions || []
      error.value = null
      return data
    } catch (e) {
      error.value = e.response?.data?.detail || '获取试卷详情失败'
      return null
    } finally {
      loading.value = false
    }
  }

  async function updatePaper(paperId, patch) {
    saving.value = true
    try {
      await papersApi.updatePaper(paperId, patch)
      if (currentPaper.value?.paper_id === paperId) {
        currentPaper.value = { ...currentPaper.value, ...patch }
      }
    } catch (e) {
      error.value = e.response?.data?.detail || '保存失败'
    } finally {
      saving.value = false
    }
  }

  async function deletePaper(paperId) {
    try {
      await papersApi.deletePaper(paperId)
      if (currentPaper.value?.paper_id === paperId) {
        currentPaper.value = null
        questions.value = []
      }
      await fetchPapers()
    } catch (e) {
      error.value = e.response?.data?.detail || '删除失败'
    }
  }

  // Question CRUD
  async function addQuestion(paperId, questionData) {
    try {
      const { data } = await papersApi.createQuestion(paperId, questionData)
      // Refresh to get the new question list
      await fetchPaper(paperId)
      return data.question_id
    } catch (e) {
      error.value = e.response?.data?.detail || '添加题目失败'
      return null
    }
  }

  async function updateQuestion(paperId, questionId, patch) {
    try {
      await papersApi.updateQuestion(paperId, questionId, patch)
      const idx = questions.value.findIndex(q => q.question_id === questionId)
      if (idx !== -1) {
        questions.value[idx] = { ...questions.value[idx], ...patch }
      }
    } catch (e) {
      error.value = e.response?.data?.detail || '更新题目失败'
    }
  }

  async function removeQuestion(paperId, questionId) {
    try {
      await papersApi.deleteQuestion(paperId, questionId)
      questions.value = questions.value.filter(q => q.question_id !== questionId)
    } catch (e) {
      error.value = e.response?.data?.detail || '删除题目失败'
    }
  }

  async function reorderQuestions(paperId, ordering) {
    try {
      await papersApi.reorderQuestions(paperId, ordering)
      // Update local order
      for (const item of ordering) {
        const q = questions.value.find(qq => qq.question_id === item.question_id)
        if (q) q.question_number = item.question_number
      }
      questions.value.sort((a, b) => a.question_number - b.question_number)
    } catch (e) {
      error.value = e.response?.data?.detail || '排序失败'
    }
  }

  async function confirmPaper(paperId) {
    try {
      await papersApi.confirmPaper(paperId)
      if (currentPaper.value) {
        currentPaper.value.status = 'confirmed'
      }
    } catch (e) {
      error.value = e.response?.data?.detail || '确认失败'
      throw e
    }
  }

  async function distributePaper(paperId, graderIds, papersZipFile, seatsConfig) {
    try {
      const { data } = await papersApi.distributePaper(paperId, graderIds, papersZipFile, seatsConfig)
      if (currentPaper.value) {
        currentPaper.value.status = 'distributed'
      }
      return data
    } catch (e) {
      error.value = e.response?.data?.detail || '发放失败'
      throw e
    }
  }

  function clearError() {
    error.value = null
  }

  return {
    papers, currentPaper, questions, loading, error, saving,
    draftPapers, activePapers, currentStatus, questionCount, allRubricsReady,
    fetchPapers, createPaper, fetchPaper, updatePaper, deletePaper,
    addQuestion, updateQuestion, removeQuestion, reorderQuestions,
    confirmPaper, distributePaper, clearError,
  }
})
