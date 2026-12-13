import SettingsPage from '../src/components/SettingsPage.vue'
import { flushPromises, mount } from './testUtils'

function response(payload, ok = true, status = 200) {
  return { ok, status, json: async () => payload }
}

function settingsPayload() {
  return {
    provider: 'dashscope',
    model: 'qwen3-vl-plus',
    has_api_key: false,
    api_key_masked: '',
    providers: {
      dashscope: { model: 'qwen3-vl-plus', has_api_key: false, api_key_masked: '' },
      gemini: { model: 'gemini-flash-latest', has_api_key: true, api_key_masked: 'gemi****-key' },
    },
    configurations: [
      {
        id: 1,
        provider: 'dashscope',
        model: 'qwen3-vl-plus',
        has_api_key: false,
        api_key_masked: '',
        is_active: true,
      },
      {
        id: 2,
        provider: 'gemini',
        model: 'gemini-flash-latest',
        has_api_key: true,
        api_key_masked: 'gemi****-key',
        is_active: false,
      },
    ],
  }
}

function copy(payload) {
  return JSON.parse(JSON.stringify(payload))
}

function setInput(element, value) {
  element.value = value
  element.dispatchEvent(new Event('input', { bubbles: true }))
}

function submitModal(wrapper) {
  wrapper.element.querySelector('.configuration-modal form').dispatchEvent(
    new Event('submit', { bubbles: true, cancelable: true }),
  )
}

describe('SettingsPage', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('列表展示已保存配置和脱敏密钥，并通过弹窗新增配置', async () => {
    const savedPayload = copy(settingsPayload())
    savedPayload.provider = 'dashscope'
    savedPayload.model = 'qwen-vl-custom'
    savedPayload.has_api_key = true
    savedPayload.api_key_masked = 'new-****-key'
    savedPayload.configurations[0].is_active = false
    savedPayload.configurations.push({
      id: 3,
      provider: 'dashscope',
      model: 'qwen-vl-custom',
      has_api_key: true,
      api_key_masked: 'new-****-key',
      is_active: true,
    })
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(settingsPayload()))
      .mockResolvedValueOnce(response(savedPayload))
    vi.stubGlobal('fetch', fetchMock)

    const wrapper = mount(SettingsPage)
    await flushPromises()
    expect(wrapper.element.querySelectorAll('tbody tr')).toHaveLength(2)
    expect(wrapper.element.textContent).toContain('qwen3-vl-plus')
    expect(wrapper.element.textContent).toContain('gemini-flash-latest')
    expect(wrapper.element.textContent).toContain('gemi****-key')

    wrapper.element.querySelector('#add-configuration').click()
    await flushPromises()
    expect(wrapper.element.querySelector('[role="dialog"]')).not.toBeNull()
    expect(wrapper.element.querySelector('#configured-model').value).toBe('qwen3-vl-plus')

    setInput(wrapper.element.querySelector('#configured-model'), 'qwen-vl-custom')
    setInput(wrapper.element.querySelector('#configured-api-key'), 'new-secret-key')
    submitModal(wrapper)
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledTimes(2)
    const [url, options] = fetchMock.mock.calls[1]
    expect(url).toBe('/settings/configurations')
    expect(options.method).toBe('POST')
    expect(JSON.parse(options.body)).toEqual({
      provider: 'dashscope',
      model: 'qwen-vl-custom',
      api_key: 'new-secret-key',
      clear_api_key: false,
    })
    expect(wrapper.element.querySelector('[role="dialog"]')).toBeNull()
    expect(wrapper.element.querySelectorAll('tbody tr')).toHaveLength(3)
    expect(wrapper.element.textContent).toContain('qwen-vl-custom')
    expect(wrapper.element.textContent).toContain('new-****-key')
    expect(wrapper.element.textContent).toContain('已添加并启用 阿里云 DashScope')
    expect(wrapper.element.textContent).not.toContain('new-secret-key')
    wrapper.unmount()
  })

  it('编辑已有配置时保留模型和脱敏密钥状态', async () => {
    const savedPayload = copy(settingsPayload())
    savedPayload.provider = 'gemini'
    savedPayload.model = 'gemini-custom'
    savedPayload.configurations[0].is_active = false
    savedPayload.configurations[1].model = 'gemini-custom'
    savedPayload.configurations[1].is_active = true
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(settingsPayload()))
      .mockResolvedValueOnce(response(savedPayload))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SettingsPage)
    await flushPromises()

    const secondRow = wrapper.element.querySelectorAll('tbody tr')[1]
    Array.from(secondRow.querySelectorAll('button'))
      .find((button) => button.textContent.trim() === '编辑')
      .click()
    await flushPromises()

    expect(wrapper.element.querySelector('#configured-provider').value).toBe('gemini')
    expect(wrapper.element.querySelector('#configured-model').value).toBe('gemini-flash-latest')
    expect(wrapper.element.querySelector('#configured-api-key').placeholder).toContain('留空保留')
    expect(wrapper.element.querySelector('.saved-key-preview').textContent).toContain('gemi****-key')

    setInput(wrapper.element.querySelector('#configured-model'), 'gemini-custom')
    submitModal(wrapper)
    await flushPromises()

    const [url, options] = fetchMock.mock.calls[1]
    expect(url).toBe('/settings/configurations/2')
    expect(options.method).toBe('PUT')
    expect(JSON.parse(options.body)).toEqual({
      provider: 'gemini',
      model: 'gemini-custom',
      api_key: null,
      clear_api_key: false,
    })
    expect(wrapper.element.textContent).toContain('gemini-custom')
    wrapper.unmount()
  })

  it('可以启用列表中的另一套模型配置', async () => {
    const activatedPayload = copy(settingsPayload())
    activatedPayload.provider = 'gemini'
    activatedPayload.model = 'gemini-flash-latest'
    activatedPayload.configurations[0].is_active = false
    activatedPayload.configurations[1].is_active = true
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(settingsPayload()))
      .mockResolvedValueOnce(response(activatedPayload))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SettingsPage)
    await flushPromises()

    const secondRow = wrapper.element.querySelectorAll('tbody tr')[1]
    Array.from(secondRow.querySelectorAll('button'))
      .find((button) => button.textContent.trim() === '启用')
      .click()
    await flushPromises()

    expect(fetchMock.mock.calls[1][0]).toBe('/settings/configurations/2/activate')
    expect(fetchMock.mock.calls[1][1].method).toBe('PUT')
    expect(wrapper.element.textContent).toContain('已启用 Google Gemini')
    expect(wrapper.element.querySelectorAll('tbody tr')[1].textContent).toContain('当前使用')
    wrapper.unmount()
  })

  it('更换服务商但未填写新密钥时阻止保存并给出提示', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response(settingsPayload()))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SettingsPage)
    await flushPromises()

    const secondRow = wrapper.element.querySelectorAll('tbody tr')[1]
    Array.from(secondRow.querySelectorAll('button'))
      .find((button) => button.textContent.trim() === '编辑')
      .click()
    await flushPromises()

    const provider = wrapper.element.querySelector('#configured-provider')
    provider.value = 'dashscope'
    provider.dispatchEvent(new Event('change', { bubbles: true }))
    await flushPromises()
    expect(wrapper.element.querySelector('#configured-api-key').placeholder).toContain('请输入新 API Key')

    submitModal(wrapper)
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('更换服务商时必须填写新 API Key')
    expect(wrapper.element.querySelector('[role="dialog"]')).not.toBeNull()
    wrapper.unmount()
  })

  it('配置弹窗圈定 Tab 焦点并在 Escape 后恢复触发按钮焦点', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(settingsPayload())))
    const wrapper = mount(SettingsPage)
    await flushPromises()
    const add = wrapper.element.querySelector('#add-configuration')
    add.focus()
    add.click()
    await flushPromises()

    const dialog = wrapper.element.querySelector('[role="dialog"]')
    const focusable = [...dialog.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])')]
    const first = focusable[0]
    const last = focusable[focusable.length - 1]
    last.focus()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(first)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(last)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(wrapper.element.querySelector('[role="dialog"]')).toBeNull()
    expect(document.activeElement).toBe(add)
    wrapper.unmount()
  })

  it('读取失败时展示错误而不显示新增弹窗', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      response({ detail: '数据库不可用' }, false, 500),
    ))
    const wrapper = mount(SettingsPage)
    await flushPromises()

    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('数据库不可用')
    expect(wrapper.element.querySelector('[role="dialog"]')).toBeNull()
    wrapper.unmount()
  })

  function rowButtons(row) {
    return Array.from(row.querySelectorAll('button'))
  }

  function rowTestButton(row) {
    return rowButtons(row).find((button) => button.textContent.trim().startsWith('测试'))
  }

  it('点击测试请求配置测试接口并在行内显示可用结果', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(settingsPayload()))
      .mockResolvedValueOnce(response({ ok: true, message: '连接正常，该配置可用。' }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SettingsPage)
    await flushPromises()

    const secondRow = wrapper.element.querySelectorAll('tbody tr')[1]
    rowTestButton(secondRow).click()
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls[1][0]).toBe('/settings/configurations/2/test')
    expect(fetchMock.mock.calls[1][1].method).toBe('POST')
    const result = secondRow.querySelector('.configuration-test-result')
    expect(result.textContent).toContain('连接正常，该配置可用。')
    expect(result.classList.contains('test-result-ok')).toBe(true)
    wrapper.unmount()
  })

  it('测试不可用时在行内显示失败原因', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(settingsPayload()))
      .mockResolvedValueOnce(response({ ok: false, message: 'API Key 无效或已被拒绝' }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SettingsPage)
    await flushPromises()

    const secondRow = wrapper.element.querySelectorAll('tbody tr')[1]
    rowTestButton(secondRow).click()
    await flushPromises()

    const result = secondRow.querySelector('.configuration-test-result')
    expect(result.textContent).toContain('API Key 无效或已被拒绝')
    expect(result.classList.contains('test-result-failed')).toBe(true)
    wrapper.unmount()
  })

  it('未保存密钥的行点击测试直接提示且不发请求', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response(settingsPayload()))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SettingsPage)
    await flushPromises()

    const firstRow = wrapper.element.querySelectorAll('tbody tr')[0]
    rowTestButton(firstRow).click()
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const result = firstRow.querySelector('.configuration-test-result')
    expect(result.textContent).toContain('该配置尚未保存 API Key')
    expect(result.classList.contains('test-result-failed')).toBe(true)
    wrapper.unmount()
  })

  it('测试请求异常时显示连接提示', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(settingsPayload()))
      .mockRejectedValueOnce(new TypeError('network'))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SettingsPage)
    await flushPromises()

    const secondRow = wrapper.element.querySelectorAll('tbody tr')[1]
    rowTestButton(secondRow).click()
    await flushPromises()

    const result = secondRow.querySelector('.configuration-test-result')
    expect(result.textContent).toContain('无法连接检测服务，测试未执行。')
    wrapper.unmount()
  })

  it('测试进行中按钮显示测试中并禁用，保存配置后清空旧结果', async () => {
    let resolveTest
    const pendingTest = new Promise((resolve) => { resolveTest = resolve })
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(settingsPayload()))
      .mockReturnValueOnce(pendingTest)
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SettingsPage)
    await flushPromises()

    const rows = () => wrapper.element.querySelectorAll('tbody tr')
    const secondRow = rows()[1]
    rowTestButton(secondRow).click()
    await flushPromises()

    expect(rowTestButton(secondRow).textContent.trim()).toBe('测试中…')
    expect(rowTestButton(secondRow).disabled).toBe(true)
    expect(rowButtons(secondRow).find((b) => b.textContent.trim() === '编辑').disabled).toBe(true)
    expect(rowTestButton(rows()[0]).disabled).toBe(true)

    resolveTest(response({ ok: true, message: '连接正常，该配置可用。' }))
    await flushPromises()
    expect(rowTestButton(secondRow).textContent.trim()).toBe('测试')
    expect(rowTestButton(secondRow).disabled).toBe(false)

    fetchMock.mockResolvedValueOnce(response({ ok: true, message: '连接正常，该配置可用。' }))
    rowTestButton(secondRow).click()
    await flushPromises()
    expect(secondRow.querySelector('.configuration-test-result')).not.toBeNull()

    const savedPayload = copy(settingsPayload())
    savedPayload.configurations.push({
      id: 3,
      provider: 'dashscope',
      model: 'qwen-vl-custom',
      has_api_key: true,
      api_key_masked: 'new-****-key',
      is_active: true,
    })
    fetchMock.mockResolvedValueOnce(response(savedPayload))
    wrapper.element.querySelector('#add-configuration').click()
    await flushPromises()
    setInput(wrapper.element.querySelector('#configured-model'), 'qwen-vl-custom')
    setInput(wrapper.element.querySelector('#configured-api-key'), 'new-secret-key')
    submitModal(wrapper)
    await flushPromises()

    expect(wrapper.element.querySelector('.configuration-test-result')).toBeNull()
    wrapper.unmount()
  })
})
