import { defineStore } from 'pinia'
import { ref, computed } from 'vue'

export const useUserStore = defineStore('user', () => {
  // ---- State ----
  const token = ref(localStorage.getItem('token') || '')
  const username = ref(localStorage.getItem('username') || '')
  const role = ref(localStorage.getItem('role') || '')

  // ---- Getters ----
  const isAuthenticated = computed(() => !!token.value)
  const isAdmin = computed(() => role.value === 'admin')

  // ---- Actions ----
  function login(accessToken, user, userRole) {
    token.value = accessToken
    username.value = user
    role.value = userRole
    localStorage.setItem('token', accessToken)
    localStorage.setItem('username', user)
    localStorage.setItem('role', userRole)
  }

  function logout() {
    token.value = ''
    username.value = ''
    role.value = ''
    localStorage.removeItem('token')
    localStorage.removeItem('username')
    localStorage.removeItem('role')
  }

  return { token, username, role, isAuthenticated, isAdmin, login, logout }
})
