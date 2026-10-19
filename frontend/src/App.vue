<script setup>
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import Sidebar from './components/Sidebar.vue'
import ThemeSwitcher from './components/ThemeSwitcher.vue'

const route = useRoute()

// Hide the sidebar on LaunchView, BatchRunView and WorkflowWorkbench
const showSidebar = computed(() => route.path !== '/launch' && route.path !== '/batch-run')
const isHomeRoute = computed(() => route.path === '/')
</script>

<template>
  <div class="app-container" :class="{ 'home-route': isHomeRoute }">
    <Sidebar v-if="showSidebar" />
    <main class="main-content">
      <router-view />
    </main>
    <ThemeSwitcher variant="floating" />
  </div>
</template>

<style scoped>
.app-container {
  display: flex;
  flex-direction: column;
  min-height: 100vh;
  background-color: var(--surface-base);
  color: var(--text-strong);
}

.app-container.home-route {
  height: 100dvh;
  min-height: 100dvh;
  overflow: hidden;
}

.main-content {
  flex: 1;
  min-height: 0;
  background-color: var(--surface-raised);
}

.home-route .main-content {
  overflow: hidden;
  background-color: var(--surface-base);
}

body {
  margin: 0;
  font-family: var(--font-sans);
}
</style>
