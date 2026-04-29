<script setup>
import { ref, reactive, onMounted, computed } from 'vue'
import { uploadSubmission, fetchSubmissionOptions } from '@/api/submission'

// ---- Form state ----
const form = reactive({
  conference: '',
  committee: '',
  studentName: '',
  delegateId: '',
  file: null,
})

const options = reactive({
  conferences: [],
  committees: [],
})

const uploading = ref(false)
const result = ref(null)     // { status: 'success' | 'error', message: '' }
const dragOver = ref(false)

// ---- Conference / Committee options ----
onMounted(async () => {
  try {
    const { data } = await fetchSubmissionOptions()
    options.conferences = data.conferences ?? []
    options.committees = data.committees ?? []
  } catch {
    // Dropdowns stay empty — user can still type free-form if needed
  }
})

// ---- File validation ----
const fileError = ref('')
function handleFileChange(e) {
  const f = e.target.files?.[0]
  validateAndSetFile(f)
}

function validateAndSetFile(f) {
  fileError.value = ''
  if (!f) {
    form.file = null
    return
  }
  if (!f.name.toLowerCase().endsWith('.docx')) {
    fileError.value = '仅支持 .docx 格式文档'
    form.file = null
    return
  }
  if (f.size > 5 * 1024 * 1024) {
    fileError.value = '文件大小不能超过 5MB'
    form.file = null
    return
  }
  form.file = f
}

// Drag & drop handlers
function onDragEnter(e) { e.preventDefault(); dragOver.value = true }
function onDragOver(e)  { e.preventDefault(); dragOver.value = true }
function onDragLeave()   { dragOver.value = false }
function onDrop(e) {
  e.preventDefault()
  dragOver.value = false
  const f = e.dataTransfer?.files?.[0]
  validateAndSetFile(f)
}

// ---- Form validation ----
const canSubmit = computed(() =>
  form.conference && form.committee && form.studentName && form.delegateId && form.file && !fileError.value
)

// ---- Submit ----
async function handleSubmit() {
  if (!canSubmit.value) return
  uploading.value = true
  result.value = null
  try {
    const { data } = await uploadSubmission({
      file: form.file,
      conference: form.conference,
      committee: form.committee,
      studentName: form.studentName,
      delegateId: form.delegateId,
    })
    result.value = { status: 'success', message: data.message || '提交成功！' }
    // Reset form on success
    form.conference = ''
    form.committee = ''
    form.studentName = ''
    form.delegateId = ''
    form.file = null
    // Clear file input
    const input = document.getElementById('file-input')
    if (input) input.value = ''
  } catch (err) {
    result.value = {
      status: 'error',
      message: err.response?.data?.detail || err.message || '提交失败，请重试',
    }
  } finally {
    uploading.value = false
  }
}
</script>

<template>
  <div class="min-h-screen bg-mun-bg font-sans">
    <!-- ======== Decorative blur streaks ======== -->
    <div class="absolute inset-0 overflow-hidden pointer-events-none">
      <div
        class="absolute w-[900px] h-px bg-mun-accent/20 blur-[48px] -rotate-[5deg]"
        style="top: 160px; left: 100px;"
      />
      <div
        class="absolute w-[700px] h-px bg-mun-accent-3/15 blur-[45px] rotate-[7deg]"
        style="top: 700px; left: 300px;"
      />
      <div
        class="absolute w-[500px] h-px bg-mun-accent-2/15 blur-[50px] -rotate-[3deg]"
        style="top: 400px; right: 600px;"
      />
    </div>

    <!-- ======== Main layout ======== -->
    <div class="relative min-h-screen flex flex-col lg:flex-row lg:items-center lg:justify-center px-6 py-12 lg:py-0 lg:px-24 gap-16 lg:gap-32">

      <!-- ---- Hero section ---- -->
      <div class="lg:max-w-[560px] shrink-0 pt-10 lg:pt-0">
        <h1 class="text-[64px] lg:text-[120px] font-bold text-white leading-tight tracking-tight">
          春秋模拟联合国
        </h1>
        <p class="text-[28px] lg:text-[60px] font-extralight text-white/90 leading-tight mt-2">
          学术测试提交系统
        </p>
        <p class="mt-6 lg:mt-8 text-base text-mun-muted leading-relaxed max-w-[380px]">
          请填写信息并上传您的学术测试文件<br/>仅支持 .docx 格式文档
        </p>
      </div>

      <!-- ---- Form Card ---- -->
      <div class="bg-mun-card rounded-xl p-8 lg:p-10 w-full max-w-[460px] shadow-2xl shadow-black/40">
        <h2 class="text-2xl font-semibold text-white mb-7">提交学术测试</h2>

        <form @submit.prevent="handleSubmit" class="space-y-7">

          <!-- Conference (会议) -->
          <div class="flex flex-col gap-1.5">
            <label class="text-[13px] font-medium text-mun-muted">会议</label>
            <div class="relative">
              <select
                v-model="form.conference"
                class="w-full h-11 bg-mun-input border border-mun-border rounded text-[15px] text-mun-muted px-3.5 appearance-none cursor-pointer focus:outline-none focus:border-mun-accent/50 transition-colors"
              >
                <option value="" disabled selected>请选择会议</option>
                <option
                  v-for="c in options.conferences"
                  :key="c"
                  :value="c"
                >{{ c }}</option>
              </select>
              <span class="absolute right-3.5 top-1/2 -translate-y-1/2 text-mun-muted pointer-events-none">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>
              </span>
            </div>
          </div>

          <!-- Committee (会场) -->
          <div class="flex flex-col gap-1.5">
            <label class="text-[13px] font-medium text-mun-muted">会场</label>
            <div class="relative">
              <select
                v-model="form.committee"
                class="w-full h-11 bg-mun-input border border-mun-border rounded text-[15px] text-mun-muted px-3.5 appearance-none cursor-pointer focus:outline-none focus:border-mun-accent/50 transition-colors"
              >
                <option value="" disabled selected>请选择会场</option>
                <option
                  v-for="c in options.committees"
                  :key="c"
                  :value="c"
                >{{ c }}</option>
              </select>
              <span class="absolute right-3.5 top-1/2 -translate-y-1/2 text-mun-muted pointer-events-none">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>
              </span>
            </div>
          </div>

          <!-- Student Name (姓名) -->
          <div class="flex flex-col gap-1.5">
            <label class="text-[13px] font-medium text-mun-muted">姓名</label>
            <input
              v-model="form.studentName"
              type="text"
              placeholder="请输入您的姓名"
              class="w-full h-11 bg-mun-input border border-mun-border rounded text-[15px] text-white px-3.5 placeholder:text-mun-muted focus:outline-none focus:border-mun-accent/50 transition-colors"
            />
          </div>

          <!-- Delegate ID (代表编号) -->
          <div class="flex flex-col gap-1.5">
            <label class="text-[13px] font-medium text-mun-muted">代表编号</label>
            <input
              v-model="form.delegateId"
              type="text"
              placeholder="请输入代表编号"
              class="w-full h-11 bg-mun-input border border-mun-border rounded text-[15px] text-white px-3.5 placeholder:text-mun-muted focus:outline-none focus:border-mun-accent/50 transition-colors"
            />
          </div>

          <!-- File Upload (文件上传) -->
          <div class="flex flex-col gap-1.5">
            <label class="text-[13px] font-medium text-mun-muted">文件上传</label>
            <input
              id="file-input"
              type="file"
              accept=".docx"
              class="hidden"
              @change="handleFileChange"
            />
            <div
              :class="[
                'flex flex-col items-center justify-center gap-2',
                'h-[120px] bg-mun-input border rounded text-center cursor-pointer transition-colors',
                dragOver
                  ? 'border-mun-accent border-2 bg-mun-accent/5'
                  : fileError
                    ? 'border-red-500/60'
                    : 'border-mun-border',
              ]"
              style="border-style: dashed;"
              @click="document.getElementById('file-input').click()"
              @dragenter="onDragEnter"
              @dragover="onDragOver"
              @dragleave="onDragLeave"
              @drop="onDrop"
            >
              <template v-if="form.file">
                <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#A03841" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/></svg>
                <span class="text-white text-sm font-medium">{{ form.file.name }}</span>
                <span class="text-mun-muted text-xs">{{ (form.file.size / 1024).toFixed(0) }} KB</span>
              </template>
              <template v-else>
                <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#A03841" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                <span class="text-white text-sm font-medium">点击或拖拽上传文件</span>
                <span class="text-mun-muted text-xs">仅支持 .docx 格式</span>
              </template>
            </div>
            <p v-if="fileError" class="text-xs text-red-400 mt-1">{{ fileError }}</p>
          </div>

          <!-- Submit Button -->
          <button
            type="submit"
            :disabled="!canSubmit || uploading"
            class="w-full h-12 bg-mun-accent hover:bg-mun-accent-2 text-white text-base font-semibold rounded transition-colors disabled:opacity-50 disabled:cursor-not-allowed mt-1"
          >
            {{ uploading ? '提交中...' : '提交' }}
          </button>

          <!-- Result feedback -->
          <div
            v-if="result"
            :class="[
              'text-sm rounded px-4 py-3 text-center',
              result.status === 'success'
                ? 'bg-green-900/30 text-green-300 border border-green-800'
                : 'bg-red-900/30 text-red-300 border border-red-800',
            ]"
          >
            {{ result.message }}
          </div>
        </form>
      </div>
    </div>
  </div>
</template>
