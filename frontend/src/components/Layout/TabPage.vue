<template>
  <router-view :route="route" />
</template>

<script setup lang="ts">
import { provide } from 'vue'
import { routeLocationKey } from 'vue-router'
import type { RouteLocationNormalizedLoaded } from 'vue-router'

/**
 * 页签容器：为该页签内部的所有组件提供独立的路由上下文，
 * 这样多个页签同时挂载时，`useRoute()` 读到的是各自页签的路由，而不是全局当前路由。
 */
const props = defineProps<{
  route: RouteLocationNormalizedLoaded
}>()

provide(routeLocationKey, props.route)
</script>
