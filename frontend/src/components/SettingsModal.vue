<template>
  <Transition name="modal-fade">
    <div v-if="isVisible" class="modal-overlay" @click.self="close">
      <div class="modal-content settings-modal">
        <div class="modal-header">
          <h3>{{ $t('settings.title') }}</h3>
          <button class="close-button" @click="close">×</button>
        </div>
        <div class="modal-body">
          <div class="settings-item">
            <label class="checkbox-label">
              <input type="checkbox" v-model="localConfig.AUTO_SHOW_ADVANCED">
              {{ $t('settings.auto_show_advanced') }}
            </label>
            <p class="setting-desc">{{ $t('settings.auto_show_advanced_desc') }}</p>
          </div>
          <div class="settings-item">
            <label class="checkbox-label">
              <input type="checkbox" v-model="localConfig.AUTO_EXPAND_MESSAGES">
              {{ $t('settings.auto_expand_messages') }}
            </label>
            <p class="setting-desc">{{ $t('settings.auto_expand_messages_desc') }}</p>
          </div>
          <div class="settings-item">
            <label class="checkbox-label">
              <input type="checkbox" v-model="localConfig.ENABLE_HELP_TOOLTIPS">
              {{ $t('settings.enable_help_tooltips') }}
            </label>
            <p class="setting-desc">{{ $t('settings.enable_help_tooltips_desc') }}</p>
          </div>
          <div class="settings-item">
            <label class="setting-label">{{ $t('settings.theme') }}</label>
            <select :value="currentTheme" class="language-select" @change="setTheme($event.target.value)">
              <option v-for="theme in THEMES" :key="theme" :value="theme">
                {{ $t(`settings.theme_${theme}`) }}
              </option>
            </select>
            <p class="setting-desc">{{ $t('settings.theme_desc') }}</p>
          </div>
          <div class="settings-item">
            <label class="setting-label">{{ $t('settings.language') }}</label>
            <select v-model="localConfig.LANGUAGE" class="language-select">
              <option value="en">English</option>
              <option value="zh">简体中文</option>
            </select>
            <p class="setting-desc">{{ $t('settings.language_desc') }}</p>
          </div>
        </div>
        <div class="modal-footer">
          <button class="cancel-button" @click="close">{{ $t('common.cancel') }}</button>
          <button class="confirm-button" @click="save">{{ $t('common.save') }}</button>
        </div>
      </div>
    </div>
  </Transition>
</template>

<script setup>
import { reactive, watch } from 'vue'
import { configStore } from '../utils/configStore.js'
import { currentTheme, setTheme, THEMES } from '../utils/theme.js'
import { useI18n } from 'vue-i18n'

const { locale } = useI18n()

const props = defineProps({
  isVisible: {
    type: Boolean,
    required: true
  }
})

const localConfig = reactive({
  AUTO_SHOW_ADVANCED: false,
  AUTO_EXPAND_MESSAGES: false,
  ENABLE_HELP_TOOLTIPS: true,
  LANGUAGE: 'en'
})

watch(() => props.isVisible, (newVal) => {
  if (newVal) {
    // Sync local state with global store when modal opens
    Object.assign(localConfig, configStore)
  }
})

const emit = defineEmits(['update:isVisible', 'close'])

const close = () => {
  emit('update:isVisible', false)
  emit('close')
}

const save = () => {
  // Commit local changes to global store
  Object.assign(configStore, localConfig)
  locale.value = localConfig.LANGUAGE
  close()
}
</script>

<style scoped>
.modal-overlay {
  position: fixed;
  inset: 0;
  background: rgb(var(--scrim-rgb) / 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 2000;
  backdrop-filter: blur(2px);
}

.modal-content.settings-modal {
  width: 500px !important;
  max-width: 90vw;
  background: var(--surface-base);
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  color: var(--text-strong);
  display: flex;
  flex-direction: column;
  box-shadow: 0 4px 20px rgb(var(--shadow-rgb) / 0.5);
}

.modal-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 16px 20px;
  border-bottom: 1px solid var(--border-strong);
}

.modal-header h3 {
  margin: 0;
  font-size: 18px;
  font-weight: 500;
}

.close-button {
  background: none;
  border: none;
  color: var(--text-muted);
  font-size: 24px;
  cursor: pointer;
  padding: 0;
  line-height: 1;
}

.close-button:hover {
  color: var(--text-strong);
}

.modal-body {
  padding: 20px;
  flex: 1;
  overflow-y: auto;
}

.settings-item {
  margin-bottom: 20px;
  padding-bottom: 20px;
  border-bottom: 1px solid rgb(var(--ink-rgb) / 0.08);
}

.settings-item:last-child {
  border-bottom: none;
  margin-bottom: 0;
  padding-bottom: 0;
}

.setting-label {
  display: block;
  color: var(--text-strong);
  font-size: 15px;
  margin-bottom: 8px;
}

.language-select {
  width: 100%;
  padding: 8px;
  background: var(--surface-raised);
  border: 1px solid var(--border-strong);
  color: var(--text-strong);
  border-radius: 4px;
  margin-bottom: 6px;
}

.checkbox-label {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--text-strong);
  font-size: 15px;
  cursor: pointer;
  user-select: none;
  margin-bottom: 6px;
}

.checkbox-label input[type="checkbox"] {
  width: 16px;
  height: 16px;
  accent-color: var(--info);
  cursor: pointer;
}

.setting-desc {
  margin-left: 26px;
  color: var(--text-secondary);
  font-size: 13px;
  line-height: 1.4;
  margin-top: 0;
}

.modal-footer {
  padding: 16px 20px;
  border-top: 1px solid var(--border-strong);
  display: flex;
  justify-content: flex-end;
  gap: 12px;
}

.confirm-button {
  background: var(--info);
  color: var(--text-on-accent);
  border: none;
  padding: 8px 16px;
  border-radius: 4px;
  cursor: pointer;
  font-size: 14px;
}

.confirm-button:hover {
  background: var(--info);
}

.cancel-button {
  background: transparent;
  color: var(--text-secondary);
  border: 1px solid var(--border-strong);
  padding: 8px 16px;
  border-radius: 4px;
  cursor: pointer;
  font-size: 14px;
}

.cancel-button:hover {
  background: rgb(var(--ink-rgb) / 0.05);
  color: var(--text-strong);
  border-color: var(--border-strong);
}

/* Transitions */
.modal-fade-enter-active,
.modal-fade-leave-active {
  transition: opacity 0.2s ease;
}

.modal-fade-enter-from,
.modal-fade-leave-to {
  opacity: 0;
}
</style>