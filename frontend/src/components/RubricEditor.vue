<template>
  <div class="rubric-editor">
    <div class="flex items-center justify-between mb-4">
      <h3 class="text-lg font-semibold text-gray-800">评分点设置</h3>
      <div class="text-sm text-gray-500">
        总分校验：<span :class="totalMatch ? 'text-emerald-600 font-bold' : 'text-red-600 font-bold'">
          得分点 {{ pointTotal }} + 论述权重 {{ discourseWeight }} = {{ grandTotal }}
        </span>
        <span v-if="!totalMatch" class="ml-2 text-red-500">（需等于 {{ maxTotal }}）</span>
      </div>
    </div>

    <!-- Scoring Points Table -->
    <div class="mb-4 overflow-x-auto">
      <table class="w-full text-sm border-collapse">
        <thead>
          <tr class="bg-gray-50 text-left">
            <th class="p-2 border w-16">编号</th>
            <th class="p-2 border">得分点描述</th>
            <th class="p-2 border w-20">分数</th>
            <th class="p-2 border">证据要求</th>
            <th class="p-2 border w-16"></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(sp, idx) in points" :key="sp.id || idx">
            <td class="p-2 border text-center text-gray-500 font-mono">{{ sp.id }}</td>
            <td class="p-2 border">
              <input
                v-model="sp.point_description"
                class="w-full p-1 border rounded focus:outline-none focus:ring-1 focus:ring-blue-400"
                @input="emitUpdate"
              />
            </td>
            <td class="p-2 border">
              <input
                v-model.number="sp.max_score"
                type="number"
                min="0"
                step="1"
                class="w-full p-1 border rounded text-center focus:outline-none focus:ring-1 focus:ring-blue-400"
                @input="emitUpdate"
              />
            </td>
            <td class="p-2 border">
              <input
                v-model="sp.evidence_requirement"
                class="w-full p-1 border rounded focus:outline-none focus:ring-1 focus:ring-blue-400"
                @input="emitUpdate"
              />
            </td>
            <td class="p-2 border text-center">
              <button
                v-if="points.length > 1"
                class="text-red-500 hover:text-red-700 text-lg leading-none"
                title="删除此得分点"
                @click="removePoint(idx)"
              >&times;</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <button
      class="text-sm text-blue-600 hover:text-blue-800 mb-4"
      @click="addPoint"
    >+ 添加得分点</button>

    <!-- Discourse Weight -->
    <div class="flex items-center gap-4 p-3 bg-gray-50 rounded-lg">
      <label class="text-sm font-medium text-gray-700 whitespace-nowrap">
        论述水平权重
      </label>
      <input
        v-model.number="discourseWeight"
        type="range"
        min="0"
        max="50"
        step="1"
        class="flex-1"
        @input="emitUpdate"
      />
      <span class="text-sm font-mono w-10 text-right">{{ discourseWeight }}</span>
      <span class="text-xs text-gray-400">/ 100</span>
    </div>

    <!-- Compiler Notes (read-only) -->
    <div v-if="compilerNotes" class="mt-4 p-3 bg-blue-50 rounded text-sm text-blue-800">
      <strong>编译器备注：</strong>{{ compilerNotes }}
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch } from 'vue'

const props = defineProps({
  scoringPoints: { type: Array, default: () => [] },
  discourseWeightProp: { type: Number, default: 15 },
  maxTotal: { type: Number, default: 100 },
  compilerNotes: { type: String, default: '' },
})

const emit = defineEmits(['update'])

const points = ref([])
const discourseWeight = ref(props.discourseWeightProp)

// Initialize from props
watch(() => props.scoringPoints, (val) => {
  if (val && val.length > 0) {
    points.value = val.map(p => ({ ...p }))
  }
}, { immediate: true })

watch(() => props.discourseWeightProp, (val) => {
  discourseWeight.value = val
}, { immediate: true })

const pointTotal = computed(() =>
  points.value.reduce((sum, p) => sum + (parseFloat(p.max_score) || 0), 0)
)

const grandTotal = computed(() => pointTotal.value + discourseWeight.value)
const totalMatch = computed(() => Math.abs(grandTotal.value - props.maxTotal) < 0.01)

function emitUpdate() {
  emit('update', {
    scoring_points: points.value.map(p => ({ ...p })),
    discourse_weight: discourseWeight.value,
  })
}

function addPoint() {
  const nextId = `P${points.value.length + 1}`
  points.value.push({
    id: nextId,
    point_description: '',
    max_score: 0,
    evidence_requirement: '',
  })
  emitUpdate()
}

function removePoint(idx) {
  points.value.splice(idx, 1)
  emitUpdate()
}
</script>
