/**
 * Vue Router 路由配置 — 本地活动规划助手
 */

import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'Home',
    component: () => import('@/views/Home.vue'),
    meta: {
      title: '今天去哪玩？',
      transition: 'fade',
    },
  },
  {
    path: '/result',
    name: 'Result',
    component: () => import('@/views/Result.vue'),
    meta: {
      title: '活动方案',
      transition: 'slide-left',
    },
  },
  {
    // 2026-09-12: 只读观测面，用于按 run 排查后端到底做了什么。
    // 默认关闭；后端未启用时页面会直接说明需要打开哪个开关。
    path: '/trace',
    name: 'TraceViewer',
    component: () => import('@/views/TraceViewer.vue'),
    meta: {
      title: 'Trace 观测',
      transition: 'fade',
    },
  },
  {
    // 2026-09-13: 只读评测报告台账。
    // 与 /trace 互补：Trace 回答"这一次运行做了什么"，
    // 本页回答"这一批评测是什么类型、验了哪些指标、哪些指标拿不到数据"。
    path: '/eval_result',
    // 下划线与连字符两种写法都接受：手输路径时很容易混
    alias: ['/eval-result'],
    name: 'EvalResultViewer',
    component: () => import('@/views/EvalResult.vue'),
    meta: {
      title: '评测报告',
      transition: 'fade',
    },
  },
  {
    // 2026-09-13: 评测流程解剖（教学面）。
    // 与 /eval_result 的分工：概览页看"一批报告的整体数字"（已投影），
    // 本页看"一道题怎么被判定"（保留完整 plan，用于理解机制）。
    path: '/eval_flow',
    alias: ['/eval-flow'],
    name: 'EvalFlow',
    component: () => import('@/views/EvalFlow.vue'),
    meta: {
      title: '评测流程解剖',
      transition: 'fade',
    },
  },
  {
    // 评测报告对比：改前 vs 改后，逐 case 变化 + 按 mode 汇总。
    path: '/eval_compare',
    alias: ['/eval-compare'],
    name: 'EvalCompare',
    component: () => import('@/views/EvalCompare.vue'),
    meta: {
      title: '评测报告对比',
      transition: 'fade',
    },
  },
  // 兼容旧路径（如果有人收藏了旧链接）
  {
    path: '/trip',
    redirect: '/',
  },
  {
    path: '/trip-result',
    redirect: '/',
  },
  // 404 兜底
  {
    path: '/:pathMatch(.*)*',
    name: 'NotFound',
    redirect: '/',
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior(_to, _from, savedPosition) {
    // 浏览器后退时恢复滚动位置，否则回到顶部
    return savedPosition || { top: 0 }
  },
})

// 全局前置守卫：更新页面标题
router.beforeEach((to, _from, next) => {
  const title = (to.meta?.title as string) || '本地活动规划助手'
  document.title = `${title} | 活动规划助手`
  next()
})

export default router
