<template>
  <div class="max-w-6xl mx-auto px-4 py-6">
    <!-- Header -->
    <div class="flex items-center justify-between mb-6">
      <div class="flex items-center gap-3">
        <button class="text-gray-400 hover:text-gray-600" @click="$router.push('/admin/papers')">
          <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" />
          </svg>
        </button>
        <input
          v-model="paperTitle"
          class="text-xl font-bold text-gray-900 bg-transparent border-b-2 border-transparent hover:border-gray-300 focus:border-blue-400 focus:outline-none px-1"
          @blur="saveTitle"
          @keyup.enter="$event.target.blur()"
        />
        <RubricStatusBadge :status="paper?.status || 'draft'" />
      </div>
      <div class="flex items-center gap-2">
        <button
          class="px-3 py-1.5 text-sm border border-gray-300 rounded-lg hover:bg-gray-50"
          :disabled="store.saving"
          @click="saveTitle"
        >{{ store.saving ? '保存中...' : '保存' }}</button>
        <button
          class="px-3 py-1.5 text-sm bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 disabled:opacity-50"
          :disabled="!store.allRubricsReady"
          @click="handleConfirm"
        >确认并发放</button>
      </div>
    </div>

    <!-- Two-column layout -->
    <div class="flex gap-6">
      <!-- Left: Question List -->
      <div class="w-64 flex-shrink-0">
        <div class="bg-white rounded-lg shadow p-3">
          <div class="text-xs font-semibold text-gray-400 uppercase mb-3">题目列表</div>
          <div
            v-for="q in questions"
            :key="q.question_id"
            class="flex items-center gap-2 p-2 rounded cursor-pointer mb-1 text-sm"
            :class="selectedQuestionId === q.question_id ? 'bg-blue-50 text-blue-700' : 'hover:bg-gray-50 text-gray-700'"
            @click="selectedQuestionId = q.question_id"
          >
            <RubricStatusBadge :status="q.rubric_status" class="scale-75" />
            <span class="flex-1 truncate">第{{ q.question_number }}题</span>
          </div>
          <div class="mt-3 pt-3 border-t">
            <button
              class="w-full py-2 text-sm text-blue-600 border border-dashed border-blue-300 rounded-lg hover:bg-blue-50"
              @click="handleAddQuestion"
            >+ 添加题目</button>
          </div>
        </div>
      </div>

      <!-- Right: Question Detail -->
      <div class="flex-1 min-w-0">
        <div v-if="!selectedQuestion" class="text-center text-gray-400 py-20">
          <p class="text-lg mb-2">选择一道题目开始编辑</p>
          <p class="text-sm">或点击左侧「添加题目」创建新题</p>
        </div>

        <div v-else class="bg-white rounded-lg shadow p-6 space-y-6">
          <!-- Question fields -->
          <div>
            <label class="block text-sm font-medium text-gray-700 mb-1">题目正文</label>
            <textarea
              v-model="selectedQuestion.question_text"
              rows="4"
              class="w-full p-3 border rounded-lg focus:outline-none focus:ring-1 focus:ring-blue-400 text-sm"
              placeholder="输入题目内容..."
              @input="debouncedSaveQuestion"
            />
          </div>

          <div>
            <label class="block text-sm font-medium text-gray-700 mb-1">
              教师评分标准（自然语言）
              <span class="text-gray-400 font-normal">— 用自然语言描述如何评分</span>
            </label>
            <textarea
              v-model="selectedQuestion.raw_teacher_input"
              rows="4"
              class="w-full p-3 border rounded-lg focus:outline-none focus:ring-1 focus:ring-blue-400 text-sm font-mono"
              placeholder="例如：提到投票权法案给10分，如果能进一步分析联邦与州权关系再给10分..."
            />
            <button
              v-if="!rubricLoading && !rubricReady"
              class="mt-2 px-3 py-1 text-sm bg-blue-600 text-white rounded hover:bg-blue-700"
              @click="handleRecompile"
            >生成评分标准</button>
          </div>

          <div>
            <label class="block text-sm font-medium text-gray-700 mb-1">题目总分</label>
            <input
              v-model.number="selectedQuestion.max_total_score"
              type="number"
              class="w-32 p-2 border rounded focus:outline-none focus:ring-1 focus:ring-blue-400 text-sm"
              @input="debouncedSaveQuestion"
            />
          </div>

          <!-- Rubric Section -->
          <div class="border-t pt-6">
            <div class="flex items-center gap-2 mb-4">
              <h3 class="text-base font-semibold text-gray-800">评分标准</h3>
              <RubricStatusBadge :status="selectedQuestion.rubric_status" />
            </div>

            <!-- Loading -->
            <div v-if="rubricLoading" class="py-8 text-center">
              <div class="inline-block w-8 h-8 border-3 border-blue-300 border-t-blue-600 rounded-full animate-spin mb-3" />
              <p class="text-sm text-gray-500">评分标准生成中...</p>
              <p v-if="rubricStreamTokens" class="text-xs text-gray-400 mt-2 font-mono max-h-20 overflow-hidden">
                {{ rubricStreamTokens.slice(-200) }}
              </p>
            </div>

            <!-- Failed -->
            <div v-else-if="rubricFailed" class="py-4 text-center">
              <p class="text-sm text-red-600 mb-2">{{ rubricError }}</p>
              <button
                class="px-3 py-1 text-sm bg-red-50 text-red-600 border border-red-200 rounded hover:bg-red-100"
                @click="handleRecompile"
              >重新生成</button>
            </div>

            <!-- Ready: Show Editor -->
            <RubricEditor
              v-else-if="rubricReady && rubricData"
              :scoring-points="rubricData.scoring_points || []"
              :discourse-weight-prop="rubricData.discourse_weight || 15"
              :max-total="selectedQuestion.max_total_score || 100"
              :compiler-notes="rubricData.compiler_notes || ''"
              @update="handleRubricUpdate"
            />
          </div>
        </div>
      </div>
    </div>

    <!-- Add Question Modal -->
    <div v-if="showAddModal" class="fixed inset-0 bg-black/30 flex items-center justify-center z-50">
      <div class="bg-white rounded-xl shadow-xl p-6 w-full max-w-lg">
        <h2 class="text-lg font-semibold mb-4">添加题目</h2>
        <div class="space-y-3">
          <div>
            <label class="block text-sm font-medium mb-1">题目正文</label>
            <textarea v-model="newQuestion.question_text" rows="3"
              class="w-full p-2 border rounded text-sm focus:outline-none focus:ring-1 focus:ring-blue-400"
              placeholder="输入题目内容..." />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">评分标准（自然语言）</label>
            <textarea v-model="newQuestion.teacher_rubric_input" rows="4"
              class="w-full p-2 border rounded text-sm focus:outline-none focus:ring-1 focus:ring-blue-400 font-mono"
              placeholder="用自然语言描述评分标准..." />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">题目总分</label>
            <input v-model.number="newQuestion.max_total_score" type="number"
              class="w-32 p-2 border rounded text-sm focus:outline-none focus:ring-1 focus:ring-blue-400" />
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-4">
          <button class="px-4 py-1.5 text-sm border rounded-lg hover:bg-gray-50" @click="showAddModal = false">取消</button>
          <button class="px-4 py-1.5 text-sm bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:opacity-50"
            :disabled="!newQuestion.question_text || !newQuestion.teacher_rubric_input"
            @click="handleAddQuestionSubmit">提交并生成</button>
        </div>
      </div>
    </div>

    <!-- Distribute Modal -->
    <div v-if="showDistributeModal" class="fixed inset-0 bg-black/30 flex items-center justify-center z-50">
      <div class="bg-white rounded-xl shadow-xl p-6 w-full max-w-md">
        <h2 class="text-lg font-semibold mb-4">确认并发放试卷</h2>
        <div class="space-y-3">
          <div>
            <label class="block text-sm font-medium mb-1">批改员列表（每行一个用户名）</label>
            <textarea v-model="distributeForm.graderIds" rows="3"
              class="w-full p-2 border rounded text-sm focus:outline-none focus:ring-1 focus:ring-blue-400"
              placeholder="reviewer1&#10;reviewer2" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">上传学生试卷 ZIP</label>
            <input type="file" accept=".zip" @change="handleZipSelect"
              class="w-full text-sm" />
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-4">
          <button class="px-4 py-1.5 text-sm border rounded-lg hover:bg-gray-50" @click="showDistributeModal = false">取消</button>
          <button class="px-4 py-1.5 text-sm bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 disabled:opacity-50"
            :disabled="!canDistribute"
            @click="handleDistribute">确认发放</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { usePaperStore } from '@/store/paper'
import { useRubricStore } from '@/store/rubric'
import RubricStatusBadge from '@/components/RubricStatusBadge.vue'
import RubricEditor from '@/components/RubricEditor.vue'

const route = useRoute()
const router = useRouter()
const store = usePaperStore()
const rubricStore = useRubricStore()

const paperId = computed(() => route.params.id)
const paper = computed(() => store.currentPaper)
const questions = computed(() => store.questions)

const paperTitle = computed({
  get: () => paper.value?.title || '',
  set: () => {},
})

const selectedQuestionId = ref(null)
const selectedQuestion = computed(() =>
  questions.value.find(q => q.question_id === selectedQuestionId.value)
)

const rubricLoading = computed(() => rubricStore.isLoading(selectedQuestionId.value))
const rubricReady = computed(() => rubricStore.isReady(selectedQuestionId.value))
const rubricFailed = computed(() => rubricStore.isFailed(selectedQuestionId.value))
const rubricError = computed(() => rubricStore.rubricErrors[selectedQuestionId.value] || '')
const rubricData = computed(() => rubricStore.rubricData[selectedQuestionId.value])
const rubricStreamTokens = ref('')

// Add question modal
const showAddModal = ref(false)
const newQuestion = ref({
  question_text: '',
  teacher_rubric_input: '',
  max_total_score: 100,
  teacher_answer: '',
})

// Distribute modal
const showDistributeModal = ref(false)
const distributeForm = ref({ graderIds: '' })
const selectedZipFile = ref(null)
const canDistribute = computed(() =>
  distributeForm.value.graderIds.trim() && selectedZipFile.value
)

let saveTimer = null
let activeEventSource = null

onMounted(async () => {
  await store.fetchPaper(paperId.value)
  if (questions.value.length > 0) {
    selectedQuestionId.value = questions.value[0].question_id
    setupRubricForCurrent()
  }
})

onBeforeUnmount(() => {
  if (activeEventSource) activeEventSource.close()
  clearTimeout(saveTimer)
})

// Watch for question selection changes
watch(selectedQuestionId, () => {
  if (selectedQuestion.value) {
    setupRubricForCurrent()
  }
})

function setupRubricForCurrent() {
  const q = selectedQuestion.value
  if (!q) return

  // Set initial rubric status from paper data
  rubricStore.setStatus(q.question_id, q.rubric_status)
  if (q.rubric_json && Object.keys(q.rubric_json).length > 0) {
    rubricStore.rubricData[q.question_id] = q.rubric_json
  }

  // If compiling, connect SSE
  if (q.rubric_status === 'compiling') {
    connectToStream(q.question_id)
  }
}

function connectToStream(questionId) {
  if (activeEventSource) activeEventSource.close()
  rubricStreamTokens.value = ''

  activeEventSource = rubricStore.connectRubricStream(questionId, {
    onToken(token) {
      rubricStreamTokens.value += token
    },
    onStatus(status) {
      // Update local question list status
      const q = questions.value.find(qq => qq.question_id === questionId)
      if (q) q.rubric_status = status
    },
    onDone(payload) {
      const q = questions.value.find(qq => qq.question_id === questionId)
      if (q) {
        q.rubric_status = payload.rubric_status || 'ready'
        q.rubric_json = payload.rubric || {}
      }
    },
    onError(msg) {
      const q = questions.value.find(qq => qq.question_id === questionId)
      if (q) q.rubric_status = 'failed'
    },
  })
}

function saveTitle() {
  if (paper.value) {
    store.updatePaper(paperId.value, { title: paperTitle.value || '未命名试卷' })
  }
}

function debouncedSaveQuestion() {
  if (saveTimer) clearTimeout(saveTimer)
  saveTimer = setTimeout(() => {
    if (selectedQuestion.value) {
      store.updateQuestion(paperId.value, selectedQuestion.value.question_id, {
        question_text: selectedQuestion.value.question_text,
        max_total_score: selectedQuestion.value.max_total_score,
      })
    }
  }, 2000)
}

function handleAddQuestion() {
  showAddModal.value = true
}

async function handleAddQuestionSubmit() {
  const id = await store.addQuestion(paperId.value, newQuestion.value)
  if (id) {
    showAddModal.value = false
    newQuestion.value = { question_text: '', teacher_rubric_input: '', max_total_score: 100, teacher_answer: '' }
    selectedQuestionId.value = id
    connectToStream(id)
  }
}

function handleRecompile() {
  if (!selectedQuestion.value) return
  rubricStore.recompileRubric(selectedQuestion.value.question_id)
  connectToStream(selectedQuestion.value.question_id)
}

function handleRubricUpdate({ scoring_points, discourse_weight }) {
  if (!selectedQuestion.value) return
  rubricStore.saveRubric(selectedQuestion.value.question_id, scoring_points, discourse_weight)
}

function handleConfirm() {
  showDistributeModal.value = true
}

function handleZipSelect(e) {
  selectedZipFile.value = e.target.files[0] || null
}

async function handleDistribute() {
  const graderIds = distributeForm.value.graderIds
    .split('\n')
    .map(s => s.trim())
    .filter(Boolean)

  try {
    await store.distributePaper(paperId.value, graderIds, selectedZipFile.value, {})
    showDistributeModal.value = false
    router.push(`/admin/grading/${paperId.value}`)
  } catch (_) {
    // Error shown by store
  }
}
</script>
