import { createApp } from 'vue'
import './assets/styles/theme.css'
import './style.css'
import App from './App.vue'
import router from './router'
import i18n from './i18n'
import './assets/styles/fonts.css'
import { initTheme } from './utils/theme.js'

initTheme()

createApp(App).use(router).use(i18n).mount('#app')
