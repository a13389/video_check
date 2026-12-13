import { defineComponent, h, provide, ref } from 'vue'
import RtspSourceModal from '../src/components/RtspSourceModal.vue'
import { flushPromises, mount } from './testUtils'

function response(payload, ok = true, status = 200) {
  return { ok, status, json: async () => payload }
}

function sourceSummary(overrides = {}) {
  return {
    configured: true,
    url: 'rtsp://192.168.1.10:554/stream',
    username_masked: 'a***',
    has_password: true,
    password_masked: '********',
    note: '客厅摄像头',
    ...overrides,
  }
}

function clickButton(root, text) {
  const button = Array.from(root.querySelectorAll('button'))
    .find((item) => item.textContent.trim() === text)
  expect(button, `找不到按钮：${text}`).toBeTruthy()
  button.click()
}

function setInput(element, value) {
  element.value = value
  element.dispatchEvent(new Event('input', { bubbles: true }))
}

function submitForm(root) {
  root.querySelector('.behavior-form').dispatchEvent(
    new Event('submit', { bubbles: true, cancelable: true }),
  )
}

function mountModal() {
  const setModalOpen = vi.fn()
  const savedEvents = []
  const Harness = defineComponent({
    setup() {
      const open = ref(false)
      provide('setModalOpen', setModalOpen)
      return () => h('div', [
        h('button', { id: 'open-rtsp', type: 'button', onClick: () => { open.value = true } }, '配置'),
        h(RtspSourceModal, {
          open: open.value,
          onClose: () => { open.value = false },
          onSaved: (payload) => { savedEvents.push(payload) },
        }),
      ])
    },
  })
  const wrapper = mount(Harness)
  return {
    wrapper,
    setModalOpen,
    savedEvents,
    openModal() {
      const trigger = wrapper.element.querySelector('#open-rtsp')
      trigger.focus()
      trigger.click()
    },
  }
}

describe('RtspSourceModal', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('打开时拉取并回显打码值，密码留空显示已保存占位', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response(sourceSummary()))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(RtspSourceModal, { open: true })
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledWith('/timeline/rtsp/source', {})
    expect(wrapper.element.querySelector('#rtsp-source-url').value).toBe('rtsp://192.168.1.10:554/stream')
    expect(wrapper.element.textContent).toContain('a***')
    expect(wrapper.element.textContent).toContain('********')
    const password = wrapper.element.querySelector('#rtsp-source-password')
    expect(password.value).toBe('')
    expect(password.getAttribute('placeholder')).toBe('已保存（留空保持不变）')
    expect(wrapper.element.querySelector('#rtsp-source-username').value).toBe('')
    expect(wrapper.element.querySelector('#rtsp-source-note').value).toBe('客厅摄像头')
    wrapper.unmount()
  })

  it('测试连接按钮展示 ok 与 message', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(sourceSummary()))
      .mockResolvedValueOnce(response({ ok: false, message: '连接超时' }))
      .mockResolvedValueOnce(response({ ok: true, message: '首帧 0.3 秒' }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(RtspSourceModal, { open: true })
    await flushPromises()

    clickButton(wrapper.element, '测试连接')
    await flushPromises()
    const [probeUrl, probeOptions] = fetchMock.mock.calls[1]
    expect(probeUrl).toBe('/timeline/rtsp/source/test')
    expect(probeOptions.method).toBe('POST')
    expect(wrapper.element.textContent).toContain('连接失败')
    expect(wrapper.element.textContent).toContain('连接超时')

    clickButton(wrapper.element, '测试连接')
    await flushPromises()
    expect(wrapper.element.textContent).toContain('连接正常')
    expect(wrapper.element.textContent).toContain('首帧 0.3 秒')
    wrapper.unmount()
  })

  it('保存失败保留输入并展示服务端错误，不关闭弹窗', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(sourceSummary()))
      .mockResolvedValueOnce(response({ detail: 'URL 内嵌用户名与显式用户名不一致' }, false, 422))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(RtspSourceModal, { open: true })
    await flushPromises()

    setInput(wrapper.element.querySelector('#rtsp-source-url'), 'rtsp://192.168.1.20:554/stream')
    setInput(wrapper.element.querySelector('#rtsp-source-username'), 'admin')
    setInput(wrapper.element.querySelector('#rtsp-source-password'), 'new-secret')
    setInput(wrapper.element.querySelector('#rtsp-source-note'), '书房')
    submitForm(wrapper.element)
    await flushPromises()

    const [saveUrl, saveOptions] = fetchMock.mock.calls[1]
    expect(saveUrl).toBe('/timeline/rtsp/source')
    expect(saveOptions.method).toBe('PUT')
    expect(JSON.parse(saveOptions.body)).toEqual({
      url: 'rtsp://192.168.1.20:554/stream', username: 'admin', password: 'new-secret', note: '书房',
    })
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('URL 内嵌用户名与显式用户名不一致')
    expect(wrapper.element.querySelector('#rtsp-source-url').value).toBe('rtsp://192.168.1.20:554/stream')
    expect(wrapper.element.querySelector('#rtsp-source-username').value).toBe('admin')
    expect(wrapper.element.querySelector('#rtsp-source-password').value).toBe('new-secret')
    expect(wrapper.element.querySelector('#rtsp-source-note').value).toBe('书房')
    expect(wrapper.element.querySelector('[role="dialog"]')).not.toBeNull()
    wrapper.unmount()
  })

  it('保存成功 emit saved 并关闭弹窗，密码留空不提交 password 字段', async () => {
    const savedSummary = sourceSummary({ url: 'rtsp://192.168.1.20:554/stream', username_masked: 'b***', note: '书房' })
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(sourceSummary()))
      .mockResolvedValueOnce(response(savedSummary))
    vi.stubGlobal('fetch', fetchMock)
    const harness = mountModal()
    harness.openModal()
    await flushPromises()

    setInput(harness.wrapper.element.querySelector('#rtsp-source-url'), 'rtsp://192.168.1.20:554/stream')
    setInput(harness.wrapper.element.querySelector('#rtsp-source-username'), 'admin2')
    setInput(harness.wrapper.element.querySelector('#rtsp-source-note'), '书房')
    submitForm(harness.wrapper.element)
    await flushPromises()

    const [, saveOptions] = fetchMock.mock.calls[1]
    expect(JSON.parse(saveOptions.body)).toEqual({
      url: 'rtsp://192.168.1.20:554/stream', username: 'admin2', note: '书房',
    })
    expect(saveOptions.body).not.toContain('password')
    expect(harness.savedEvents).toEqual([savedSummary])
    expect(harness.wrapper.element.querySelector('[role="dialog"]')).toBeNull()
    expect(document.activeElement.id).toBe('open-rtsp')
    harness.wrapper.unmount()
  })

  it('显式清除已保存凭据时提交 null 用户名和空密码', async () => {
    const cleared = sourceSummary({ username_masked: null, has_password: false, password_masked: null })
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(sourceSummary()))
      .mockResolvedValueOnce(response(cleared))
    vi.stubGlobal('fetch', fetchMock)
    const harness = mountModal()
    harness.openModal()
    await flushPromises()

    const clear = harness.wrapper.element.querySelector('#rtsp-source-clear-credentials')
    expect(clear).not.toBeNull()
    clear.click()
    await flushPromises()
    expect(harness.wrapper.element.querySelector('#rtsp-source-username').disabled).toBe(true)
    expect(harness.wrapper.element.querySelector('#rtsp-source-password').disabled).toBe(true)
    submitForm(harness.wrapper.element)
    await flushPromises()

    const [, saveOptions] = fetchMock.mock.calls[1]
    expect(JSON.parse(saveOptions.body)).toEqual({
      url: 'rtsp://192.168.1.10:554/stream', username: null, password: '', note: '客厅摄像头',
    })
    expect(harness.savedEvents).toEqual([cleared])
    expect(harness.wrapper.element.querySelector('[role="dialog"]')).toBeNull()
    harness.wrapper.unmount()
  })

  it('弹窗初始聚焦并将 Tab 焦点限制在弹窗内', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response(sourceSummary()))
    vi.stubGlobal('fetch', fetchMock)
    const harness = mountModal()
    harness.openModal()
    await flushPromises()

    expect(harness.wrapper.element.querySelector('.modal-backdrop .configuration-modal[role="dialog"]')).not.toBeNull()
    expect(document.activeElement.id).toBe('rtsp-source-url')
    const dialog = harness.wrapper.element.querySelector('[role="dialog"]')
    const save = [...dialog.querySelectorAll('button')].find((button) => button.textContent.trim() === '保存配置')
    save.focus()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement.id).toBe('rtsp-source-url')
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(save)
    harness.wrapper.unmount()
  })

  it('Escape 关闭弹窗、恢复触发按钮焦点并通知 setModalOpen', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response(sourceSummary()))
    vi.stubGlobal('fetch', fetchMock)
    const harness = mountModal()
    harness.openModal()
    await flushPromises()

    expect(document.activeElement.id).toBe('rtsp-source-url')
    expect(harness.setModalOpen).toHaveBeenLastCalledWith(true)

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(harness.wrapper.element.querySelector('[role="dialog"]')).toBeNull()
    expect(document.activeElement.id).toBe('open-rtsp')
    expect(harness.setModalOpen).toHaveBeenLastCalledWith(false)
    harness.wrapper.unmount()
  })

  it('已保存用户名留空保存被阻止，URL 内嵌用户名时放行', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(sourceSummary()))
      .mockResolvedValueOnce(response(sourceSummary({ url: 'rtsp://bob:pw@192.168.1.10:554/stream', username_masked: 'b***' })))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(RtspSourceModal, { open: true })
    await flushPromises()

    setInput(wrapper.element.querySelector('#rtsp-source-url'), 'rtsp://192.168.1.30:554/stream')
    submitForm(wrapper.element)
    await flushPromises()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('已保存的用户名不支持留空清除')
    expect(wrapper.element.querySelector('[role="dialog"]')).not.toBeNull()

    setInput(wrapper.element.querySelector('#rtsp-source-url'), 'rtsp://bob:pw@192.168.1.10:554/stream')
    submitForm(wrapper.element)
    await flushPromises()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    const [, saveOptions] = fetchMock.mock.calls[1]
    expect(saveOptions.method).toBe('PUT')
    expect(JSON.parse(saveOptions.body)).toMatchObject({ url: 'rtsp://bob:pw@192.168.1.10:554/stream', username: null })
    wrapper.unmount()
  })
})
