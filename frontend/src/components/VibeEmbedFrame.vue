<template>
  <iframe
    ref="frameRef"
    :src="iframeSrc"
    class="vibe-frame"
    :style="{ height: props.height, minHeight: props.minHeight }"
    :title="props.title"
    allow="fullscreen; clipboard-read; clipboard-write"
    referrerpolicy="no-referrer-when-downgrade"
    @load="syncTheme"
  />
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useAppStore } from '@/stores/app'

/**
 * 复用的 Vibe-Trading 内嵌 iframe（带宿主主题同步）。
 *
 * - src 固定为 /vibe<path>?embed=1&theme=...，隐藏 Vibe 自带侧边栏。
 * - 主题切换走同源 postMessage，不重载 iframe，保留页面状态。
 * - 仅在 path 变化时更新 src。
 */
const props = withDefaults(
  defineProps<{
    path: string
    title?: string
    height?: string
    minHeight?: string
  }>(),
  {
    title: 'Vibe-Trading',
    // 铺满整个标签页内容区（header 60 + 页签栏 40 + footer 60 + 内容内边距 48）
    height: 'calc(100vh - 208px)',
    minHeight: '420px'
  }
)

const appStore = useAppStore()
const frameRef = ref<HTMLIFrameElement | null>(null)

const iframeSrc = ref('')
watch(
  () => props.path,
  (path) => {
    const normalized = path.startsWith('/') ? path : `/${path}`
    iframeSrc.value = `/vibe${normalized}?embed=1&theme=${appStore.isDarkTheme ? 'dark' : 'light'}`
  },
  { immediate: true }
)

const syncTheme = () => {
  frameRef.value?.contentWindow?.postMessage(
    { type: 'vibe-theme', theme: appStore.isDarkTheme ? 'dark' : 'light' },
    window.location.origin
  )
}
watch(() => appStore.isDarkTheme, syncTheme)
</script>

<style scoped>
.vibe-frame {
  display: block;
  width: 100%;
  border: 0;
  background: transparent;
}
</style>
