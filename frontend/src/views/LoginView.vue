<script setup>
import { ref } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { useUserStore } from '@/store/user'
import api from '@/api/request'

const router = useRouter()
const route = useRoute()
const userStore = useUserStore()

const username = ref('')
const password = ref('')
const error = ref('')
const loading = ref(false)

async function handleLogin() {
  if (!username.value.trim() || !password.value.trim()) return
  error.value = ''
  loading.value = true

  try {
    const res = await api.post('/auth/login', {
      username: username.value.trim(),
      password: password.value,
    })
    userStore.login(
      res.data.access_token,
      res.data.username,
      res.data.role,
    )
    const redirect = route.query.redirect
    if (res.data.role === 'admin' && !redirect) {
      router.push('/admin/papers')
    } else {
      router.push(redirect || '/workspace')
    }
  } catch (err) {
    error.value = err.response?.data?.detail || '登录失败，请检查用户名和密码'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="min-h-screen flex items-center justify-center bg-slate-100">
    <div class="bg-white shadow-lg rounded-2xl p-8 w-full max-w-md">
      <h1 class="text-2xl font-bold text-center text-slate-800 mb-6">
        MUN 学术测评审阅系统
      </h1>
      <form @submit.prevent="handleLogin" class="space-y-4">
        <div v-if="error" class="bg-red-50 border border-red-200 text-red-700 text-sm rounded-lg px-4 py-2">
          {{ error }}
        </div>
        <div>
          <label class="block text-sm font-medium text-slate-600 mb-1">
            用户名
          </label>
          <input
            v-model="username"
            type="text"
            autocomplete="username"
            placeholder="输入用户名"
            class="w-full border border-slate-300 rounded-lg px-4 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent"
          />
        </div>
        <div>
          <label class="block text-sm font-medium text-slate-600 mb-1">
            密码
          </label>
          <input
            v-model="password"
            type="password"
            autocomplete="current-password"
            placeholder="输入密码"
            class="w-full border border-slate-300 rounded-lg px-4 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent"
          />
        </div>
        <button
          type="submit"
          :disabled="loading"
          class="w-full bg-indigo-600 text-white font-medium py-2.5 rounded-lg hover:bg-indigo-700 transition-colors disabled:opacity-50"
        >
          {{ loading ? '登录中...' : '登录' }}
        </button>
      </form>
    </div>
  </div>
</template>
