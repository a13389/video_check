import { createApp, nextTick } from 'vue'

export function mount(component, props = {}) {
  const element = document.createElement('div')
  document.body.appendChild(element)
  const app = createApp(component, props)
  const vm = app.mount(element)

  return {
    element,
    vm,
    unmount() {
      app.unmount()
      element.remove()
    },
  }
}

export async function flushPromises() {
  await nextTick()
  await new Promise((resolve) => setTimeout(resolve, 0))
  await nextTick()
}
