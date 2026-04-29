<script setup>
/**
 * WorkspaceView — 双盲批改工作台 (Module 3 frontend)
 *
 * 后端返回的 annotated_html_document 通过 v-html 直接渲染。
 * 不再需要 Iframe 包装 —— Vue 的 v-html 指令完整保留 <mark> 标签和 CSS 样式。
 */
import { ref, onMounted } from 'vue'
import { useUserStore } from '@/store/user'
import { useRouter } from 'vue-router'
import api from '@/api/request'

const userStore = useUserStore()
const router = useRouter()

const task = ref(null)
const loading = ref(false)
const errorMsg = ref('')
const humanScore = ref(0)

async function fetchNextTask() {
  loading.value = true
  errorMsg.value = ''
  task.value = null
  try {
    const { data } = await api.get('/v3/grading/next_task')
    task.value = data
    humanScore.value = data.ai_evaluations?.final_score ?? 0
  } catch (err) {
    if (err.response?.status === 404) {
      errorMsg.value = '所有任务已完成'
    } else {
      errorMsg.value = err.response?.data?.detail || err.message
    }
  } finally {
    loading.value = false
  }
}

async function submitScore() {
  if (!task.value) return
  try {
    await api.post(`/v3/grading/tasks/${task.value.task_id}/submit`, {
      human_score: humanScore.value,
    })
    await fetchNextTask()
  } catch (err) {
    errorMsg.value = err.response?.data?.detail || err.message
  }
}

function handleLogout() {
  userStore.logout()
  router.push('/login')
}

onMounted(() => {
  fetchNextTask()
})
</script>

<template>
  <div class="min-h-screen bg-slate-50">
    <!-- Top bar -->
    <header class="bg-white shadow-sm border-b border-slate-200 px-6 py-3 flex items-center justify-between">
      <h1 class="text-lg font-semibold text-slate-700">双盲批改工作台</h1>
      <button
        @click="handleLogout"
        class="text-sm text-slate-500 hover:text-red-600 transition-colors"
      >
        退出登录
      </button>
    </header>

    <!-- Main content -->
    <main class="max-w-4xl mx-auto py-8 px-4">
      <!-- Loading -->
      <div v-if="loading" class="text-center text-slate-500 py-20">
        正在加载下一道题目...
      </div>

      <!-- All-done state -->
      <div v-else-if="errorMsg" class="text-center py-20">
        <p class="text-slate-500 text-lg">{{ errorMsg }}</p>
        <button
          @click="fetchNextTask"
          class="mt-4 text-indigo-600 hover:text-indigo-800 text-sm"
        >
          重新检查
        </button>
      </div>

      <!-- Task card -->
      <div v-else-if="task" class="space-y-6">
        <!-- Blind code -->
        <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-5">
          <span class="text-xs text-slate-400 uppercase tracking-wide">双盲编号</span>
          <p class="text-2xl font-mono font-bold text-indigo-700 mt-1">
            {{ task.blind_tracking_code }}
          </p>
          <p class="text-sm text-slate-500 mt-1">
            题目：{{ task.question_text }}
          </p>
        </div>

        <!-- Annotated answer -->
        <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-5">
          <h2 class="text-sm font-semibold text-slate-500 uppercase tracking-wide mb-3">
            学生答卷（AI 标注版）
          </h2>
          <div
            class="marked-answer prose prose-slate max-w-none"
            v-html="task.annotated_html_document"
          />
        </div>

        <!-- AI score details -->
        <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-5">
          <h2 class="text-sm font-semibold text-slate-500 uppercase tracking-wide mb-3">
            AI 评分详情
          </h2>
          <dl class="grid grid-cols-2 gap-3 text-sm">
            <div>
              <dt class="text-slate-400">AI 总分</dt>
              <dd class="text-lg font-bold text-slate-800">
                {{ task.ai_evaluations?.final_score ?? '-' }}
              </dd>
            </div>
            <div>
              <dt class="text-slate-400">论述评分</dt>
              <dd class="text-lg font-bold text-slate-800">
                {{ task.ai_evaluations?.discourse_score?.score ?? '-' }}
              </dd>
            </div>
          </dl>

          <!-- Point evaluations -->
          <div class="mt-4 space-y-2">
            <div
              v-for="pe in task.ai_evaluations?.point_evaluations ?? []"
              :key="pe.point_id"
              class="flex items-start gap-3 border-b border-slate-100 pb-2"
            >
              <span
                :class="pe.is_hit
                  ? 'bg-green-100 text-green-700'
                  : 'bg-red-100 text-red-700'"
                class="text-xs font-mono px-2 py-0.5 rounded"
              >
                {{ pe.point_id }}
              </span>
              <span class="text-sm text-slate-600 flex-1">{{ pe.reasoning }}</span>
              <span v-if="pe.is_hit && !pe.quote_verified" class="text-xs text-amber-600">
                证据未验证
              </span>
            </div>
          </div>
        </div>

        <!-- Human score input -->
        <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-5">
          <h2 class="text-sm font-semibold text-slate-500 uppercase tracking-wide mb-3">
            人工评分
          </h2>
          <div class="flex items-center gap-4">
            <input
              v-model.number="humanScore"
              type="number"
              step="0.1"
              min="0"
              class="w-32 border border-slate-300 rounded-lg px-4 py-2.5 text-lg font-mono focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
            <button
              @click="submitScore"
              class="bg-indigo-600 text-white font-medium px-6 py-2.5 rounded-lg hover:bg-indigo-700 transition-colors"
            >
              提交评分
            </button>
          </div>
        </div>
      </div>
    </main>
  </div>
</template>
