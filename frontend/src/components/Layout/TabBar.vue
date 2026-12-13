<template>
  <div class="tab-bar" @wheel.prevent="handleWheel">
    <el-scrollbar ref="scrollbarRef" class="tab-scroll">
      <div class="tab-list">
        <div
          v-for="tab in tabsStore.tabs"
          :key="tab.key"
          class="tab-item"
          :class="{ active: tab.key === tabsStore.activeKey, affix: tab.affix }"
          @click="switchTab(tab)"
          @auxclick.middle="closeTab(tab)"
          @contextmenu.prevent="openContextMenu($event, tab)"
        >
          <span class="tab-dot" :class="{ visible: tab.key === tabsStore.activeKey }" />
          <span class="tab-title" :title="tab.title">{{ tab.title }}</span>
          <el-icon
            v-if="tab.closable"
            class="tab-close"
            @click.stop="closeTab(tab)"
          >
            <Close />
          </el-icon>
        </div>
      </div>
    </el-scrollbar>

    <div class="tab-actions">
      <el-tooltip content="刷新当前页" placement="bottom">
        <el-button type="text" class="action-btn" @click="refreshTab()">
          <el-icon><Refresh /></el-icon>
        </el-button>
      </el-tooltip>
      <el-tooltip content="关闭其它页" placement="bottom">
        <el-button type="text" class="action-btn" @click="closeOthers(tabsStore.activeTab)">
          <el-icon><CircleClose /></el-icon>
        </el-button>
      </el-tooltip>
    </div>

    <!-- 右键菜单 -->
    <ul
      v-if="contextMenu.visible"
      class="tab-context-menu"
      :style="{ left: contextMenu.x + 'px', top: contextMenu.y + 'px' }"
    >
      <li @click="refreshTab(contextMenu.tab)">刷新</li>
      <li
        :class="{ disabled: !canClose(contextMenu.tab) }"
        @click="canClose(contextMenu.tab) && closeTab(contextMenu.tab)"
      >关闭</li>
      <li @click="closeOthers(contextMenu.tab)">关闭其它</li>
      <li
        :class="{ disabled: !hasLeft(contextMenu.tab) }"
        @click="hasLeft(contextMenu.tab) && closeLeft(contextMenu.tab)"
      >关闭左侧</li>
      <li
        :class="{ disabled: !hasRight(contextMenu.tab) }"
        @click="hasRight(contextMenu.tab) && closeRight(contextMenu.tab)"
      >关闭右侧</li>
      <li @click="closeAll">全部关闭</li>
    </ul>
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Close, Refresh, CircleClose } from '@element-plus/icons-vue'
import { useTabsStore } from '@/stores/tabs'
import type { TabItem } from '@/stores/tabs'

const router = useRouter()
const tabsStore = useTabsStore()
const scrollbarRef = ref()

const contextMenu = reactive({
  visible: false,
  x: 0,
  y: 0,
  tab: null as TabItem | null
})

const go = (fullPath: string | null) => {
  if (fullPath) router.push(fullPath)
}

const switchTab = (tab: TabItem) => {
  if (tab.key === tabsStore.activeKey) return
  // 由路由监听统一更新激活页签，避免导航被拦截时状态错乱
  router.push(tab.route.fullPath)
}

const closeTab = (tab: TabItem | null) => {
  if (!tab) return
  const target = tabsStore.closeTab(tab.key)
  go(target)
}

const closeOthers = (tab?: TabItem | null) => {
  if (!tab) return
  go(tabsStore.closeOthers(tab.key))
}

const closeLeft = (tab: TabItem | null) => {
  if (!tab) return
  go(tabsStore.closeLeft(tab.key))
}

const closeRight = (tab: TabItem | null) => {
  if (!tab) return
  go(tabsStore.closeRight(tab.key))
}

const closeAll = () => {
  go(tabsStore.closeAll())
}

const refreshTab = (tab?: TabItem | null) => {
  const target = tab || tabsStore.activeTab
  if (!target) return
  if (target.key !== tabsStore.activeKey) {
    switchTab(target)
  }
  tabsStore.refreshTab(target.key)
}

const canClose = (tab: TabItem | null) => !!tab && tab.closable
const hasLeft = (tab: TabItem | null) => {
  if (!tab) return false
  return tabsStore.tabs.findIndex(t => t.key === tab.key) > 0
}
const hasRight = (tab: TabItem | null) => {
  if (!tab) return false
  const index = tabsStore.tabs.findIndex(t => t.key === tab.key)
  return index !== -1 && index < tabsStore.tabs.length - 1
}

const openContextMenu = (event: MouseEvent, tab: TabItem) => {
  contextMenu.tab = tab
  contextMenu.x = event.clientX
  contextMenu.y = event.clientY
  contextMenu.visible = true
}

const closeContextMenu = () => {
  contextMenu.visible = false
}

const handleWheel = (event: WheelEvent) => {
  const wrap = scrollbarRef.value?.wrapRef as HTMLElement | undefined
  if (!wrap) return
  wrap.scrollLeft += event.deltaY || event.deltaX
}

onMounted(() => {
  document.addEventListener('click', closeContextMenu)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', closeContextMenu)
})
</script>

<style lang="scss" scoped>
.tab-bar {
  position: relative;
  display: flex;
  align-items: center;
  height: 40px;
  padding: 0 8px;
  background-color: var(--el-bg-color);
  border-bottom: 1px solid var(--el-border-color-light);
  user-select: none;
}

.tab-scroll {
  flex: 1;
  min-width: 0;

  :deep(.el-scrollbar__bar.is-horizontal) {
    display: none;
  }
}

.tab-list {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 0;
  white-space: nowrap;
}

.tab-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  background-color: var(--el-fill-color-light);
  color: var(--el-text-color-regular);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.2s ease;

  &:hover {
    color: var(--el-color-primary);
    border-color: var(--el-color-primary-light-7);
  }

  &.active {
    color: var(--el-color-primary);
    background-color: var(--el-color-primary-light-9);
    border-color: var(--el-color-primary-light-5);
  }

  .tab-dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background-color: transparent;
    flex-shrink: 0;

    &.visible {
      background-color: var(--el-color-primary);
    }
  }

  .tab-title {
    max-width: 160px;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .tab-close {
    font-size: 12px;
    border-radius: 50%;

    &:hover {
      background-color: var(--el-color-primary-light-7);
    }
  }
}

.tab-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  margin-left: 8px;
  border-left: 1px solid var(--el-border-color-lighter);
  padding-left: 8px;

  .action-btn {
    width: 28px;
    height: 28px;
    padding: 0;
    border-radius: 50%;
    color: var(--el-text-color-regular);

    &:hover {
      color: var(--el-color-primary);
      background-color: var(--el-fill-color-light);
    }
  }
}

.tab-context-menu {
  position: fixed;
  z-index: 3000;
  min-width: 120px;
  margin: 0;
  padding: 6px 0;
  list-style: none;
  background-color: var(--el-bg-color-overlay);
  border: 1px solid var(--el-border-color-light);
  border-radius: 6px;
  box-shadow: var(--el-box-shadow-light);

  li {
    padding: 6px 16px;
    font-size: 12px;
    color: var(--el-text-color-regular);
    cursor: pointer;

    &:hover {
      background-color: var(--el-fill-color-light);
      color: var(--el-color-primary);
    }

    &.disabled {
      color: var(--el-text-color-disabled);
      cursor: not-allowed;

      &:hover {
        background-color: transparent;
        color: var(--el-text-color-disabled);
      }
    }
  }
}
</style>
