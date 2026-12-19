<template>
  <div class="basic-layout">
    <!-- 侧边栏 -->
    <aside
      class="sidebar"
      :class="{ collapsed: appStore.sidebarCollapsed }"
      :style="{ width: appStore.actualSidebarWidth + 'px' }"
    >
      <div class="sidebar-header">
        <div class="logo">
          <img src="/logo.svg" alt="TradingAgents-CN" />
          <span v-show="!appStore.sidebarCollapsed" class="logo-text">
            TradingAgents-CN
          </span>
        </div>
      </div>

      <nav class="sidebar-nav">
        <SidebarMenu />
      </nav>

      <div class="sidebar-footer">
        <UserProfile />
      </div>
    </aside>

    <!-- 点击蒙层：移动端展开时，点击空白处收起侧边栏 -->
    <div
      v-if="isMobile && !appStore.sidebarCollapsed"
      class="sidebar-overlay"
      @click="appStore.setSidebarCollapsed(true)"
    ></div>

    <!-- 主内容区 -->
    <div class="main-container" :style="{ marginLeft: appStore.actualSidebarWidth + 'px' }" @click="handleMainClick">
      <!-- 顶部导航栏 -->
      <header class="header">
        <div class="header-left">
          <el-button
            type="text"
            @click.stop="appStore.toggleSidebar()"
            class="sidebar-toggle"
          >
            <el-icon><Expand v-if="appStore.sidebarCollapsed" /><Fold v-else /></el-icon>
          </el-button>

          <Breadcrumb />
        </div>

        <div class="header-right">
          <HeaderActions />
        </div>
      </header>

      <!-- 多页签栏 -->
      <TabBar />

      <!-- 页面内容：每个页签一个独立实例，切换时仅隐藏而不销毁 -->
      <main class="main-content">
        <div
          v-for="tab in mountedTabs"
          :key="`${tab.key}@${tab.version}`"
          v-show="tab.key === tabsStore.activeKey"
          class="tab-pane"
        >
          <div class="content-wrapper">
            <TabPage :route="tab.route as any" />
          </div>
        </div>
      </main>

      <!-- 页脚 -->
      <footer class="footer">
        <AppFooter />
      </footer>
    </div>

    <!-- 回到顶部 -->
    <el-backtop :right="40" :bottom="40" />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useAppStore } from '@/stores/app'
import { useTabsStore } from '@/stores/tabs'
import SidebarMenu from '@/components/Layout/SidebarMenu.vue'
import UserProfile from '@/components/Layout/UserProfile.vue'
import Breadcrumb from '@/components/Layout/Breadcrumb.vue'
import HeaderActions from '@/components/Layout/HeaderActions.vue'
import AppFooter from '@/components/Layout/AppFooter.vue'
import TabBar from '@/components/Layout/TabBar.vue'
import TabPage from '@/components/Layout/TabPage.vue'
import { Expand, Fold } from '@element-plus/icons-vue'

const appStore = useAppStore()
const tabsStore = useTabsStore()
const router = useRouter()
const route = useRoute()
const { width } = useWindowSize()

// 路由变化时登记/激活页签（多页签：同时打开多个业务页面）
watch(
  () => route.fullPath,
  () => {
    if (route.meta?.hideTab) return
    // 仪表板作为固定页签常驻
    tabsStore.ensureAffixTab(router.resolve('/dashboard') as any)
    tabsStore.addTab(route as any)
  },
  { immediate: true }
)

// 移动端判断
const isMobile = computed(() => width.value < 768)

// 只挂载访问过的页签（固定页签在首次访问前不加载，避免后台重复请求）
const mountedTabs = computed(() => tabsStore.tabs.filter(tab => tab.visited))

// 页签切换后通知图表等组件重新计算尺寸（隐藏时容器尺寸为 0）
watch(
  () => tabsStore.activeKey,
  async () => {
    await nextTick()
    window.dispatchEvent(new Event('resize'))
  }
)

// 点击主内容时，若移动端且侧边栏已展开，则收起
const handleMainClick = () => {
  if (isMobile.value && !appStore.sidebarCollapsed) {
    appStore.setSidebarCollapsed(true)
  }
}

// 监听窗口大小变化：在小屏幕上自动折叠侧边栏
watch(width, (newWidth) => {
  if (newWidth < 768 && !appStore.sidebarCollapsed) {
    appStore.setSidebarCollapsed(true)
  }
})

// 路由变化时，移动端收起侧边栏
watch(() => route.fullPath, () => {
  if (isMobile.value) {
    appStore.setSidebarCollapsed(true)
  }
})
</script>

<style lang="scss" scoped>
.basic-layout {
  min-height: 100vh;
  background-color: var(--el-bg-color-page);
}

.sidebar-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.35);
  z-index: 950; // 低于侧边栏(1000)，高于内容区
}

.sidebar {
  position: fixed;
  top: 0;
  left: 0;
  height: 100vh;
  background-color: var(--el-bg-color);
  border-right: 1px solid var(--el-border-color-light);
  transition: width 0.3s ease;
  z-index: 1000;
  display: flex;
  flex-direction: column;

  &.collapsed {
    width: 64px !important;
  }

  .sidebar-header {
    height: 60px;
    display: flex;
    align-items: center;
    padding: 0 16px;
    border-bottom: 1px solid var(--el-border-color-lighter);

    .logo {
      display: flex;
      align-items: center;
      gap: 12px;

      img {
        width: 32px;
        height: 32px;
      }

      .logo-text {
        font-size: 18px;
        font-weight: 600;
        color: var(--el-text-color-primary);
        white-space: nowrap;
      }
    }
  }

  .sidebar-nav {
    flex: 1;
    overflow-y: auto;
    padding: 8px 0;
  }

  .sidebar-footer {
    border-top: 1px solid var(--el-border-color-lighter);
    padding: 8px;
  }
}

.main-container {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  transition: margin-left 0.3s ease;
}

.header {
  height: 60px;
  background-color: var(--el-bg-color);
  border-bottom: 1px solid var(--el-border-color-light);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 24px;
  position: sticky;
  top: 0;
  z-index: 999;

  .header-left {
    display: flex;
    align-items: center;
    gap: 16px;

    .sidebar-toggle {
      padding: 8px;

      .el-icon {
        font-size: 18px;
      }
    }
  }

  .header-right {
    display: flex;
    align-items: center;
    gap: 16px;
  }
}

.main-content {
  flex: 1;
  padding: 24px;
  min-height: calc(100vh - 60px - 40px - 60px); // 减去header、页签栏和footer高度

  .content-wrapper {
    /* 让标签页内容铺满整个页签区域，不再限制最大宽度 */
    width: 100%;
    max-width: none;
    margin: 0;
  }
}

.tab-pane {
  width: 100%;
}

.footer {
  height: 60px;
  background-color: var(--el-bg-color);
  border-top: 1px solid var(--el-border-color-light);
  display: flex;
  align-items: center;
  justify-content: center;
}

// 响应式设计
@media (max-width: 768px) {
  .sidebar {
    transform: translateX(-100%);

    &:not(.collapsed) {
      transform: translateX(0);
    }
  }

  .main-container {
    margin-left: 0 !important;
  }

  .main-content {
    padding: 16px;
  }

  .header {
    padding: 0 16px;
  }
}
</style>
