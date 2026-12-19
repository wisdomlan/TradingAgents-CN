<template>
  <el-menu
    :default-active="activeMenu"
    :collapse="appStore.sidebarCollapsed"
    :unique-opened="true"
    router
    class="sidebar-menu"
  >
    <el-menu-item index="/dashboard">
      <el-icon><Odometer /></el-icon>
      <template #title>仪表板</template>
    </el-menu-item>

    <el-menu-item index="/learning">
      <el-icon><Reading /></el-icon>
      <template #title>学习中心</template>
    </el-menu-item>

    <!-- Vibe-Trading：内嵌 React SPA。宿主侧边栏为唯一菜单，
         点击在当前页 iframe 中打开对应 Vibe 功能（隐藏 Vibe 自带侧边栏），不新开窗口。 -->
    <el-sub-menu index="/vibe-trading" class="vibe-menu-entry">
      <template #title>
        <el-icon><DataAnalysis /></el-icon>
        <span>Vibe-Trading</span>
      </template>
      <el-menu-item
        v-for="item in vibeMenuItems"
        :key="item.path"
        :index="vibeRoute(item.path)"
      >
        {{ item.label }}
      </el-menu-item>
    </el-sub-menu>

    <el-sub-menu index="/analysis">
      <template #title>
        <el-icon><TrendCharts /></el-icon>
        <span>股票分析</span>
      </template>
      <el-menu-item index="/analysis/single">单股分析</el-menu-item>
      <el-menu-item index="/analysis/batch">批量分析</el-menu-item>
    </el-sub-menu>

    <el-menu-item index="/tasks">
      <el-icon><List /></el-icon>
      <template #title>任务中心</template>
    </el-menu-item>

    <el-menu-item index="/screening">
      <el-icon><Search /></el-icon>
      <template #title>股票筛选</template>
    </el-menu-item>

    <el-menu-item index="/favorites">
      <el-icon><Star /></el-icon>
      <template #title>我的自选股</template>
    </el-menu-item>

    <el-menu-item index="/risk-monitoring">
      <el-icon><DataLine /></el-icon>
      <template #title>风控与监控</template>
    </el-menu-item>

    <!-- 系统管理：仅保留 Vibe 中没有的宿主独有页面。Vibe 的「设置」是全局唯一
         设置入口，故此处不再重复“设置”命名；定时任务由 Vibe 的「定时任务」承载。 -->
    <el-sub-menu index="/settings">
      <template #title>
        <el-icon><Setting /></el-icon>
        <span>系统管理</span>
      </template>

      <!-- 系统配置 -->
      <el-sub-menu index="/settings-config">
        <template #title>系统配置</template>
        <el-menu-item index="/settings/config">配置管理</el-menu-item>
        <el-menu-item index="/settings/cache">缓存管理</el-menu-item>
      </el-sub-menu>

      <!-- 运维管理 -->
      <el-sub-menu index="/settings-admin">
        <template #title>运维管理</template>
        <el-menu-item index="/settings/database">数据库管理</el-menu-item>
        <el-menu-item index="/settings/logs">操作日志</el-menu-item>
        <el-menu-item index="/settings/system-logs">系统日志</el-menu-item>
        <el-menu-item index="/settings/sync">多数据源同步</el-menu-item>
        <el-menu-item index="/settings/data-quality">数据质量管理</el-menu-item>
        <el-menu-item index="/settings/trading-calendar">交易日历</el-menu-item>
        <el-menu-item index="/settings/auxiliary-data">辅助行情数据</el-menu-item>
        <el-menu-item index="/settings/usage">使用统计</el-menu-item>
      </el-sub-menu>
    </el-sub-menu>

    <el-menu-item index="/about">
      <el-icon><InfoFilled /></el-icon>
      <template #title>关于</template>
    </el-menu-item>
  </el-menu>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useAppStore } from '@/stores/app'
import {
  Odometer,
  Reading,
  TrendCharts,
  Search,
  Star,
  List,
  Setting,
  InfoFilled,
  DataLine,
  DataAnalysis
} from '@element-plus/icons-vue'

const route = useRoute()
const appStore = useAppStore()

const activeMenu = computed(() => route.path)

// Vibe-Trading 各功能页，对应 vibe/frontend/src/components/layout/navigation.ts。
// 宿主侧边栏用一个子菜单统一承载，点击在当前页 iframe 内打开对应功能。
const vibeMenuItems = [
  { label: '智能体', path: '/' },
  { label: '分析报告', path: '/reports' },
  { label: '研究项目', path: '/projects' },
  { label: '模拟交易', path: '/paper-trading' },
  { label: '投资组合', path: '/portfolio' },
  { label: 'Alpha Zoo', path: '/alpha-zoo' },
  { label: '研究实验室', path: '/research-lab' },
  { label: '期权实验室', path: '/options' },
  { label: '相关性分析', path: '/correlation' },
  { label: '定时任务', path: '/scheduled' },
  { label: '运行状态', path: '/runtime' },
  // 「设置」已合并到宿主的配置管理（/settings/config 的 Vibe-Trading 设置标签），
  // 不再作为 Vibe 子菜单项；旧地址 /vibe-app/settings 会重定向到该标签。
]

// 映射到宿主内嵌路由 /vibe-app/<path>，由 VibeWorkspace 在 iframe 中
// 加载 /vibe/<path>?embed=1；根路径 "/智能体" 对应 /vibe-app。
const vibeRoute = (path: string) => (path === '/' ? '/vibe-app' : `/vibe-app${path}`)
</script>

<style lang="scss" scoped>
.sidebar-menu {
  border: none;
  height: 100%;

  :deep(.el-menu-item),
  :deep(.el-sub-menu__title) {
    height: 48px;
    line-height: 48px;
  }

  :deep(.el-menu-item.is-active) {
    background-color: var(--el-color-primary-light-9);
    color: var(--el-color-primary);
  }
}
</style>
