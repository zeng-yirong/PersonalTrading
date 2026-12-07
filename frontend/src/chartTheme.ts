import { onBeforeUnmount, onMounted } from 'vue'

/** Canvas charts need resolved colors rather than CSS variable expressions. */
export function chartInk(token: string, darkColor: string): string {
  const root = document.documentElement
  return root.dataset.theme === 'light'
    ? getComputedStyle(root).getPropertyValue(token).trim() || darkColor
    : darkColor
}

export function onChartThemeChange(redraw: () => void) {
  let observer: MutationObserver | undefined
  onMounted(() => {
    observer = new MutationObserver(redraw)
    observer.observe(document.documentElement, { attributeFilter: ['data-theme'] })
  })
  onBeforeUnmount(() => observer?.disconnect())
}
