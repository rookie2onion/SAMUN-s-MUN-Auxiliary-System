<template>
  <div class="max-w-5xl mx-auto px-4 py-8">
    <div class="flex items-center justify-between mb-6">
      <h1 class="text-2xl font-bold text-gray-900">试卷管理</h1>
      <button
        class="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 text-sm font-medium"
        @click="handleCreate"
      >
        + 新建试卷
      </button>
    </div>

    <!-- Papers Table -->
    <div class="bg-white rounded-lg shadow overflow-hidden">
      <table class="w-full text-sm" v-if="papers.length > 0">
        <thead>
          <tr class="bg-gray-50 text-left text-gray-500">
            <th class="p-3 pl-4">试卷标题</th>
            <th class="p-3">题目数</th>
            <th class="p-3">状态</th>
            <th class="p-3">创建时间</th>
            <th class="p-3 pr-4 text-right">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="paper in papers"
            :key="paper.paper_id"
            class="border-t hover:bg-gray-50 transition-colors"
          >
            <td class="p-3 pl-4 font-medium text-gray-900 cursor-pointer"
                @click="$router.push(`/admin/papers/${paper.paper_id}`)">
              {{ paper.title }}
            </td>
            <td class="p-3 text-gray-600">{{ paper.question_count }}</td>
            <td class="p-3">
              <RubricStatusBadge :status="paper.status" />
            </td>
            <td class="p-3 text-gray-500">{{ formatDate(paper.created_at) }}</td>
            <td class="p-3 pr-4 text-right space-x-2">
              <button
                class="text-blue-600 hover:text-blue-800 text-sm"
                @click="$router.push(`/admin/papers/${paper.paper_id}`)"
              >编辑</button>
              <button
                v-if="paper.status === 'draft' || paper.status === 'rubrics_ready'"
                class="text-red-500 hover:text-red-700 text-sm"
                @click="handleDelete(paper.paper_id)"
              >删除</button>
              <button
                v-if="paper.status === 'distributed' || paper.status === 'grading' || paper.status === 'completed'"
                class="text-gray-600 hover:text-gray-800 text-sm"
                @click="$router.push(`/admin/grading/${paper.paper_id}`)"
              >批改进度</button>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="p-12 text-center text-gray-400">
        <p class="text-lg mb-2">暂无试卷</p>
        <p class="text-sm">点击「新建试卷」开始创建</p>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, computed } from 'vue'
import { useRouter } from 'vue-router'
import { usePaperStore } from '@/store/paper'
import RubricStatusBadge from '@/components/RubricStatusBadge.vue'

const router = useRouter()
const store = usePaperStore()
const papers = computed(() => store.papers)

onMounted(() => {
  store.fetchPapers()
})

async function handleCreate() {
  const paperId = await store.createPaper('未命名试卷')
  if (paperId) {
    router.push(`/admin/papers/${paperId}`)
  }
}

async function handleDelete(paperId) {
  if (!confirm('确定删除此试卷？此操作不可撤销。')) return
  await store.deletePaper(paperId)
}

function formatDate(ts) {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  return d.toLocaleDateString('zh-CN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}
</script>
