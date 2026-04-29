<template>
  <div class="max-w-6xl mx-auto px-4 py-8">
    <div class="flex items-center gap-3 mb-6">
      <button class="text-gray-400 hover:text-gray-600" @click="$router.push('/admin/papers')">
        <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" />
        </svg>
      </button>
      <h1 class="text-2xl font-bold text-gray-900">批改管理</h1>
      <RubricStatusBadge v-if="gradingData" :status="gradingData.paper_status" />
    </div>

    <div v-if="loading" class="text-center py-20 text-gray-400">
      <div class="inline-block w-8 h-8 border-3 border-blue-300 border-t-blue-600 rounded-full animate-spin mb-3" />
      <p>加载中...</p>
    </div>

    <div v-else-if="!gradingData" class="text-center py-20 text-gray-400">
      <p class="text-lg">无法加载批改数据</p>
    </div>

    <template v-else>
      <!-- Batch Tasks -->
      <div v-if="gradingData.grading_tasks.length > 0" class="mb-8">
        <h2 class="text-lg font-semibold text-gray-800 mb-3">批阅任务</h2>
        <div v-for="task in gradingData.grading_tasks" :key="task.task_id"
          class="bg-white rounded-lg shadow p-4 mb-3">
          <div class="flex items-center justify-between mb-2">
            <span class="text-sm text-gray-500 font-mono">{{ task.task_id.slice(0, 12) }}...</span>
            <RubricStatusBadge :status="task.status" />
          </div>
          <div class="text-sm text-gray-600">
            题目数：{{ task.question_ids.length }} | 批改员：{{ task.grader_ids.join(', ') }}
          </div>
          <div v-if="task.grade_result" class="mt-3">
            <p class="text-sm text-gray-500">学生数：{{ task.grade_result.students?.length || 0 }}</p>
          </div>
          <div class="mt-2">
            <button
              class="text-sm text-blue-600 hover:text-blue-800"
              @click="showTaskDetail = task"
            >查看详情</button>
          </div>
        </div>
      </div>

      <!-- Questions Overview -->
      <div class="mb-8">
        <h2 class="text-lg font-semibold text-gray-800 mb-3">试卷结构</h2>
        <div class="bg-white rounded-lg shadow p-4">
          <div v-for="q in gradingData.questions" :key="q.question_id"
            class="flex items-center justify-between py-2 border-b last:border-0 text-sm">
            <span>第{{ q.question_number }}题: {{ q.question_text.slice(0, 50) }}{{ q.question_text.length > 50 ? '...' : '' }}</span>
            <RubricStatusBadge :status="q.rubric_status" />
          </div>
        </div>
      </div>

      <!-- Task Detail Modal -->
      <div v-if="showTaskDetail" class="fixed inset-0 bg-black/30 flex items-center justify-center z-50">
        <div class="bg-white rounded-xl shadow-xl p-6 w-full max-w-2xl max-h-[80vh] overflow-y-auto">
          <div class="flex items-center justify-between mb-4">
            <h3 class="text-lg font-semibold">任务详情</h3>
            <button class="text-gray-400 hover:text-gray-600 text-xl leading-none" @click="showTaskDetail = null">&times;</button>
          </div>
          <div class="space-y-4">
            <p class="text-sm text-gray-500">Task ID: {{ showTaskDetail.task_id }}</p>
            <p class="text-sm">状态: <RubricStatusBadge :status="showTaskDetail.status" /></p>
            <p class="text-sm">批改员: {{ showTaskDetail.grader_ids.join(', ') }}</p>

            <!-- Students -->
            <div v-if="showTaskDetail.grade_result?.students">
              <h4 class="text-sm font-semibold mb-2">学生成绩</h4>
              <table class="w-full text-sm">
                <thead>
                  <tr class="bg-gray-50 text-left">
                    <th class="p-2 border">姓名</th>
                    <th class="p-2 border">总分</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="s in showTaskDetail.grade_result.students" :key="s.name || s.姓名" class="border-t">
                    <td class="p-2 border">{{ s.representative || s.姓名 || s.name }}</td>
                    <td class="p-2 border">{{ s.final_score || s.total_score || 0 }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { usePaperStore } from '@/store/paper'
import { getGradingOverview } from '@/api/papers'
import RubricStatusBadge from '@/components/RubricStatusBadge.vue'

const route = useRoute()
const store = usePaperStore()

const paperId = computed(() => route.params.paperId)
const gradingData = ref(null)
const loading = ref(true)
const showTaskDetail = ref(null)

onMounted(async () => {
  try {
    const { data } = await getGradingOverview(paperId.value)
    gradingData.value = data
  } catch (_) {
    // Error handled below
  } finally {
    loading.value = false
  }
})
</script>
