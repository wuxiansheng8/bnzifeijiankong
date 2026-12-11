import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      component: () => import('@/views/Login.vue'),
      meta: { title: '登录', public: true },
    },
    {
      path: '/',
      component: () => import('@/layouts/MainLayout.vue'),
      children: [
        { path: '', redirect: '/overview' },
        {
          path: 'overview',
          component: () => import('@/views/Overview.vue'),
          meta: { title: '资费监控' },
        },
        {
          path: 'price-alerts',
          component: () => import('@/views/PriceAlerts.vue'),
          meta: { title: '价格异动' },
        },
        {
          path: 'positions',
          component: () => import('@/views/Positions.vue'),
          meta: { title: '仓位与订单' },
        },
        {
          path: 'settings',
          component: () => import('@/views/Settings.vue'),
          meta: { title: '全局设置' },
        },
        {
          path: 'logs',
          component: () => import('@/views/Logs.vue'),
          meta: { title: '日志' },
        },
      ],
    },
  ],
})

router.beforeEach((to) => {
  document.title = (to.meta.title ? `${String(to.meta.title)} · ` : '') + '币安合约监控'
  if (to.meta.public) {
    return true
  }
  const auth = useAuthStore()
  if (!auth.loggedIn) {
    return '/login'
  }
  return true
})

export default router
