<template>
  <label class="theme-switcher" :class="variant">
    <span class="theme-swatch" aria-hidden="true">
      <i v-for="theme in THEMES" :key="theme" :data-theme="theme" />
    </span>
    <select
      :value="currentTheme"
      :aria-label="$t('settings.theme')"
      :title="$t('settings.theme')"
      @change="onChange"
    >
      <option v-for="theme in THEMES" :key="theme" :value="theme">
        {{ $t(`settings.theme_${theme}`) }}
      </option>
    </select>
  </label>
</template>

<script setup>
import { currentTheme, setTheme, THEMES } from '../utils/theme.js'

defineProps({
  variant: { type: String, default: 'inline' }
})

const onChange = (event) => setTheme(event.target.value)
</script>

<style scoped>
.theme-switcher {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 4px 10px 4px 8px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--surface-raised);
  color: var(--text-secondary);
  box-shadow: var(--shadow-soft);
  font-size: 12px;
}

.theme-switcher.floating {
  position: fixed;
  right: 16px;
  bottom: 16px;
  z-index: 500;
  opacity: 0.75;
  transition: opacity 0.2s ease;
}

.theme-switcher.floating:hover,
.theme-switcher.floating:focus-within {
  opacity: 1;
}

.theme-swatch {
  display: inline-flex;
  gap: 3px;
}

.theme-swatch i {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  border: 1px solid var(--border-strong);
  background: var(--surface-base);
}

.theme-swatch i[data-theme='paper'] {
  background: #f1ede4;
}

.theme-swatch i[data-theme='parchment'] {
  background: #e3cfaa;
}

.theme-swatch i[data-theme='graphite'] {
  background: #3a352c;
}

select {
  appearance: none;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  padding-right: 2px;
}

select:focus {
  outline: none;
}

select option {
  color: var(--text-strong);
  background: var(--surface-raised);
}
</style>
