<template>
  <div class="vibe-workspace">
    <VibeEmbedFrame :path="subPath" title="Vibe-Trading" />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import VibeEmbedFrame from '@/components/VibeEmbedFrame.vue'

/**
 * Vibe-Trading 内嵌容器：宿主侧边栏是唯一菜单，点击 Vibe 功能后在主页面
 * 的页签内通过 iframe 加载对应 SPA 页面（?embed=1 隐藏 Vibe 自带侧边栏），
 * 不新开窗口。路由 /vibe-app/<path> 映射到后端 /vibe/<path>。
 */
const route = useRoute()

const subPath = computed(() => {
  const prefix = '/vibe-app'
  if (!route.path.startsWith(prefix)) return '/'
  const rest = route.path.slice(prefix.length).replace(/^\/+/, '')
  return rest ? `/${rest}` : '/'
})
</script>

<style scoped>
.vibe-workspace {
  width: 100%;
}
</style>
