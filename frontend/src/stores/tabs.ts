import { defineStore } from 'pinia'
import { shallowReactive } from 'vue'
import type { RouteLocationNormalizedLoaded, RouteRecordName } from 'vue-router'

/**
 * 每个标签页独立持有的路由快照。
 *
 * 多个页签同时挂载时，页签内部的 `useRoute()` 不能都读到全局当前路由，
 * 否则非激活页签会看到别的页面的参数。这里为每个页签保存一份快照，
 * 由 TabPage 组件通过 provide(routeLocationKey) 注入给页签内部组件。
 */
export interface TabRouteSnapshot {
  path: string
  fullPath: string
  name?: RouteRecordName | null
  params: Record<string, any>
  query: Record<string, any>
  hash: string
  meta: Record<string, any>
  matched: any[]
}

export interface TabItem {
  /** 页签唯一标识，使用路由 path（同一页面不同 query 复用同一页签） */
  key: string
  title: string
  /** 固定页签（不可关闭），例如仪表板 */
  affix: boolean
  closable: boolean
  /** 版本号，递增后强制重新挂载页面（刷新页签 / 参数变化） */
  version: number
  /** 是否已被访问过（未访问的页签先不挂载，避免后台页面重复请求接口） */
  visited: boolean
  route: TabRouteSnapshot
}

function createSnapshot(route: RouteLocationNormalizedLoaded): TabRouteSnapshot {
  return shallowReactive<TabRouteSnapshot>({
    path: route.path,
    fullPath: route.fullPath,
    name: route.name,
    params: { ...route.params },
    query: { ...route.query },
    hash: route.hash,
    meta: { ...route.meta },
    matched: route.matched
  }) as TabRouteSnapshot
}

function syncSnapshot(target: TabRouteSnapshot, route: RouteLocationNormalizedLoaded) {
  target.path = route.path
  target.fullPath = route.fullPath
  target.name = route.name
  target.params = { ...route.params }
  target.query = { ...route.query }
  target.hash = route.hash
  target.meta = { ...route.meta }
  target.matched = route.matched
}

function buildTitle(route: RouteLocationNormalizedLoaded): string {
  const base = (route.meta?.title as string) || String(route.name || route.path)
  if (route.meta?.dynamicTabTitle) {
    const suffix = Object.values(route.params || {})
      .filter(v => v !== undefined && v !== null && v !== '')
      .join('/')
    if (suffix) return `${base} · ${suffix}`
  }
  return base
}

export const useTabsStore = defineStore('tabs', {
  state: () => ({
    tabs: [] as TabItem[],
    activeKey: ''
  }),

  getters: {
    activeTab(state): TabItem | undefined {
      return state.tabs.find(tab => tab.key === state.activeKey)
    },
    activeIndex(state): number {
      return state.tabs.findIndex(tab => tab.key === state.activeKey)
    }
  },

  actions: {
    /** 路由变化时登记/激活页签 */
    addTab(route: RouteLocationNormalizedLoaded) {
      if (!route.path || route.meta?.hideTab) return

      const key = route.path
      const existing = this.tabs.find(tab => tab.key === key)

      if (existing) {
        const fullPathChanged = existing.route.fullPath !== route.fullPath
        syncSnapshot(existing.route, route)
        existing.title = buildTitle(route)
        existing.affix = !!route.meta?.affixTab
        existing.closable = !existing.affix
        existing.visited = true
        // 保持原有行为：同一页面但参数/query 变化时重新挂载页面
        if (fullPathChanged) {
          existing.version += 1
        }
        this.activeKey = key
        return
      }

      this.tabs.push({
        key,
        title: buildTitle(route),
        affix: !!route.meta?.affixTab,
        closable: !route.meta?.affixTab,
        version: 0,
        visited: true,
        route: createSnapshot(route)
      })
      this.activeKey = key
    },

    /** 登记固定页签（不激活），例如仪表板 */
    ensureAffixTab(route: RouteLocationNormalizedLoaded) {
      if (!route.path || this.tabs.some(tab => tab.key === route.path)) return

      this.tabs.unshift({
        key: route.path,
        title: buildTitle(route),
        affix: true,
        closable: false,
        version: 0,
        visited: false,
        route: createSnapshot(route)
      })
    },

    /** 关闭页签，返回需要跳转的路径（关闭的是当前页签时） */
    closeTab(key: string): string | null {
      const index = this.tabs.findIndex(tab => tab.key === key)
      if (index === -1) return null

      const tab = this.tabs[index]
      if (!tab.closable) return null

      this.tabs.splice(index, 1)
      if (this.activeKey !== key) return null

      const next = this.tabs[index] || this.tabs[index - 1]
      this.activeKey = next?.key || ''
      return next?.route.fullPath || '/dashboard'
    },

    closeOthers(key: string): string | null {
      const target = this.tabs.find(tab => tab.key === key)
      if (!target) return null

      this.tabs = this.tabs.filter(tab => tab.affix || tab.key === key)
      this.activeKey = key
      return target.route.fullPath
    },

    closeLeft(key: string): string | null {
      const index = this.tabs.findIndex(tab => tab.key === key)
      if (index <= 0) return null

      const removedActive = this.tabs
        .slice(0, index)
        .some(tab => tab.key === this.activeKey && tab.closable)

      this.tabs = this.tabs.filter((tab, i) => i >= index || tab.affix)

      if (removedActive) {
        this.activeKey = key
        return this.tabs.find(tab => tab.key === key)?.route.fullPath || null
      }
      return null
    },

    closeRight(key: string): string | null {
      const index = this.tabs.findIndex(tab => tab.key === key)
      if (index === -1 || index === this.tabs.length - 1) return null

      const removedActive = this.tabs
        .slice(index + 1)
        .some(tab => tab.key === this.activeKey && tab.closable)

      this.tabs = this.tabs.filter((tab, i) => i <= index || tab.affix)

      if (removedActive) {
        this.activeKey = key
        return this.tabs.find(tab => tab.key === key)?.route.fullPath || null
      }
      return null
    },

    closeAll(): string | null {
      this.tabs = this.tabs.filter(tab => tab.affix)
      const target = this.tabs[0]
      this.activeKey = target?.key || ''
      return target?.route.fullPath || '/dashboard'
    },

    /** 刷新页签：版本号递增，页面重新挂载 */
    refreshTab(key: string) {
      const tab = this.tabs.find(item => item.key === key)
      if (!tab) return
      tab.version += 1
      this.activeKey = key
    },

    reset() {
      this.tabs = []
      this.activeKey = ''
    }
  }
})
