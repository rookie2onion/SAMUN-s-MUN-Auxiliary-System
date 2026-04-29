<template>
  <span
    :class="badgeClass"
    class="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium"
  >
    <span v-if="status === 'compiling'" class="mr-1.5 h-2 w-2 rounded-full animate-pulse"
          :class="dotClass" />
    {{ label }}
  </span>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  status: { type: String, required: true },
})

const label = computed(() => {
  const map = {
    pending: '待处理',
    compiling: '生成中',
    ready: '已就绪',
    confirmed: '已确认',
    failed: '生成失败',
    draft: '草稿',
    rubrics_ready: '待确认',
    distributed: '已发放',
    grading: '批改中',
    completed: '已完成',
  }
  return map[props.status] || props.status
})

const badgeClass = computed(() => {
  const map = {
    pending: 'bg-gray-100 text-gray-600',
    compiling: 'bg-blue-50 text-blue-700 border border-blue-200',
    ready: 'bg-emerald-50 text-emerald-700 border border-emerald-200',
    confirmed: 'bg-green-100 text-green-800',
    failed: 'bg-red-50 text-red-700 border border-red-200',
    draft: 'bg-gray-100 text-gray-600',
    rubrics_ready: 'bg-amber-50 text-amber-700 border border-amber-200',
    distributed: 'bg-violet-50 text-violet-700 border border-violet-200',
    grading: 'bg-blue-50 text-blue-700',
    completed: 'bg-emerald-100 text-emerald-800',
  }
  return map[props.status] || 'bg-gray-100 text-gray-600'
})

const dotClass = computed(() => {
  if (props.status === 'compiling') return 'bg-blue-500'
  return ''
})
</script>
