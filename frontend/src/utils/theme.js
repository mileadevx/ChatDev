import { ref } from 'vue'

export const THEMES = ['paper', 'parchment', 'graphite']

const STORAGE_KEY = 'chatdev.theme'
const DEFAULT_THEME = 'paper'

/** Bumped after a theme change so JS consumers can re-read resolved tokens. */
export const themeVersion = ref(0)

export const currentTheme = ref(DEFAULT_THEME)

function isTheme(value) {
  return THEMES.includes(value)
}

export function applyTheme(name) {
  const theme = isTheme(name) ? name : DEFAULT_THEME
  currentTheme.value = theme
  document.documentElement.dataset.theme = theme

  const meta = document.querySelector('meta[name="theme-color"]')
  if (meta) {
    meta.setAttribute(
      'content',
      getComputedStyle(document.documentElement)
        .getPropertyValue('--surface-base')
        .trim()
    )
  }
  themeVersion.value += 1
  return theme
}

export function setTheme(name) {
  const theme = applyTheme(name)
  try {
    localStorage.setItem(STORAGE_KEY, theme)
  } catch {
    /* private mode: theme still applies for this page */
  }
}

export function initTheme() {
  let stored = null
  try {
    stored = localStorage.getItem(STORAGE_KEY)
  } catch {
    /* ignore */
  }
  applyTheme(isTheme(stored) ? stored : DEFAULT_THEME)
}

export function cycleTheme() {
  const index = THEMES.indexOf(currentTheme.value)
  setTheme(THEMES[(index + 1) % THEMES.length])
}

/** Resolved token value, for places that cannot use CSS var() (SVG props, JS math). */
export function getThemeColor(token, fallback = '') {
  // eslint-disable-next-line no-unused-expressions
  themeVersion.value
  const value = getComputedStyle(document.documentElement)
    .getPropertyValue(token)
    .trim()
  return value || fallback
}
