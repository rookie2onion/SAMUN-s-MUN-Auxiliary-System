import { createRouter, createWebHistory } from 'vue-router'

const routes = [
  {
    path: '/login',
    name: 'Login',
    component: () => import('@/views/LoginView.vue'),
    meta: { requiresAuth: false },
  },
  {
    path: '/workspace',
    name: 'Workspace',
    component: () => import('@/views/WorkspaceView.vue'),
    meta: { requiresAuth: true },
  },
  {
    path: '/admin/papers',
    name: 'PaperList',
    component: () => import('@/views/PaperListView.vue'),
    meta: { requiresAuth: true, requiresAdmin: true },
  },
  {
    path: '/admin/papers/:id',
    name: 'PaperEditor',
    component: () => import('@/views/PaperEditorView.vue'),
    meta: { requiresAuth: true, requiresAdmin: true },
  },
  {
    path: '/admin/grading/:paperId',
    name: 'GradingOverview',
    component: () => import('@/views/GradingOverviewView.vue'),
    meta: { requiresAuth: true, requiresAdmin: true },
  },
  {
    path: '/submit',
    name: 'SubmissionForm',
    component: () => import('@/views/SubmissionFormView.vue'),
    meta: { requiresAuth: false },
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/workspace',
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

// ---- Global navigation guard ----
router.beforeEach((to, _from, next) => {
  const token = localStorage.getItem('token')
  const role = localStorage.getItem('role')

  if (to.meta.requiresAuth && !token) {
    // Block unauthenticated access to protected routes
    next({ name: 'Login', query: { redirect: to.fullPath } })
  } else if (to.meta.requiresAdmin && role !== 'admin') {
    // Block non-admin access to admin routes
    next({ name: 'Workspace' })
  } else if (to.name === 'Login' && token) {
    // Already logged in — go to appropriate landing page
    if (role === 'admin') {
      next({ name: 'PaperList' })
    } else {
      next({ name: 'Workspace' })
    }
  } else {
    next()
  }
})

export default router
