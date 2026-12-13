import BehaviorManagementPage from '../src/components/BehaviorManagementPage.vue'
import { flushPromises, mount } from './testUtils'

function response(payload, ok = true, status = 200) {
  return { ok, status, json: async () => payload }
}

function behavior(overrides = {}) {
  return {
    id: 'behavior-1', name: '写作业', kind: 'continuous', version: 1,
    evidence_prompt: '人物正在书桌前书写', exclusions: '仅坐着不算',
    enabled: true, default_selected: true, include_daily_summary: true,
    merge_gap_seconds: 30, pair_window_seconds: 60, group_gap_seconds: 120,
    template_key: 'homework', validation_status: 'unverified',
    created_at: '2026-12-05T00:00:00+00:00', updated_at: '2026-12-05T00:00:00+00:00',
    ...overrides,
  }
}

function clickButton(root, text, scope = root) {
  const button = Array.from(scope.querySelectorAll('button'))
    .find((item) => item.textContent.trim() === text)
  expect(button, `找不到按钮：${text}`).toBeTruthy()
  button.click()
}

function setInput(element, value) {
  element.value = value
  element.dispatchEvent(new Event('input', { bubbles: true }))
}

function openAdvancedRules(root) {
  const details = root.querySelector('.behavior-rules')
  expect(details, '找不到高级事件规则').not.toBeNull()
  if (!details.open) details.querySelector('summary').click()
  expect(details.open).toBe(true)
}

function submitForm(wrapper) {
  wrapper.element.querySelector('.behavior-form').dispatchEvent(
    new Event('submit', { bubbles: true, cancelable: true }),
  )
}

describe('BehaviorManagementPage', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('首次加载展示默认选中、规则摘要和未验证标签，并新增自定义行为', async () => {
    const initial = [behavior({
      name: '写作业与阅读长时间专注行为',
      evidence_prompt: '人物正在书桌前书写，持续翻阅书本并使用纸笔记录，画面中有清楚可见的学习动作和物品',
    }), behavior({
      id: 'behavior-2', name: '疑似物品送达', kind: 'instant',
      default_selected: false, template_key: 'delivery',
    })]
    const created = behavior({ id: 'behavior-3', name: '练琴', default_selected: false })
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(initial))
      .mockResolvedValueOnce(response(created, true, 201))
    vi.stubGlobal('fetch', fetchMock)
    const changed = vi.fn()
    const wrapper = mount(BehaviorManagementPage, { onChanged: changed })
    await flushPromises()

    const table = wrapper.element.querySelector('.behavior-table')
    expect(table).not.toBeNull()
    const rows = table.querySelectorAll('tbody tr')
    expect(rows).toHaveLength(2)
    expect(rows[0].textContent).toContain('写作业')
    expect(rows[0].textContent).toContain('持续行为')
    expect(rows[0].textContent).toContain('人物正在书桌前书写')
    expect(rows[0].textContent).toContain('仅坐着不算')
    expect(rows[0].textContent).toContain('版本 1')
    expect(rows[0].querySelector('.behavior-rule').getAttribute('title')).toContain('人物正在书桌前书写')
    expect(rows[0].querySelector('.behavior-rule-summary')?.textContent).toContain('中断桥接 30 秒')
    expect(rows[1].querySelector('.behavior-rule-summary')?.textContent).toContain('60 秒成对')
    expect(rows[1].querySelector('.behavior-rule-summary')?.textContent).toContain('120 秒归并')
    expect(rows[0].querySelector('.behavior-rule-summary input')).toBeNull()
    expect(wrapper.element.querySelector('#add-behavior').classList.contains('ui-button', 'ui-button-primary')).toBe(true)
    const back = [...wrapper.element.querySelectorAll('button')].find((button) => button.textContent.trim() === '返回检测')
    expect(back.classList.contains('behavior-back', 'ui-button', 'ui-button-ghost')).toBe(true)
    expect(rows[0].querySelector('.behavior-kind-badge.kind-continuous')).not.toBeNull()
    expect(rows[0].querySelector('.behavior-version')).not.toBeNull()
    const edit = [...rows[0].querySelectorAll('button')].find((button) => button.textContent.trim() === '编辑')
    const remove = [...rows[0].querySelectorAll('button')].find((button) => button.textContent.trim() === '删除')
    expect(edit.classList.contains('ui-button-secondary')).toBe(true)
    expect(remove.classList.contains('ui-button-danger')).toBe(true)
    for (const action of ['编辑', '复制', '停用', '删除']) {
      expect([...rows[0].querySelectorAll('button')].some((button) => button.textContent.trim() === action)).toBe(true)
    }
    expect(wrapper.element.textContent).toContain('默认选中')
    expect(wrapper.element.textContent).toContain('未验证')
    clickButton(wrapper.element, '新增行为')
    await flushPromises()
    expect(wrapper.element.querySelector('.behavior-form-grid')).not.toBeNull()
    const cancel = [...wrapper.element.querySelectorAll('.behavior-form-actions button')].find((button) => button.textContent.trim() === '取消')
    const save = [...wrapper.element.querySelectorAll('.behavior-form-actions button')].find((button) => button.textContent.trim() === '保存行为')
    expect(cancel.classList.contains('ui-button', 'ui-button-secondary')).toBe(true)
    expect(save.classList.contains('ui-button', 'ui-button-primary')).toBe(true)
    openAdvancedRules(wrapper.element)
    await flushPromises()
    expect(wrapper.element.querySelector('#behavior-merge-gap')).not.toBeNull()
    expect(wrapper.element.querySelector('#behavior-pair-window')).toBeNull()
    const kind = wrapper.element.querySelector('#behavior-kind')
    kind.value = 'instant'
    kind.dispatchEvent(new Event('change', { bubbles: true }))
    await flushPromises()
    expect(wrapper.element.querySelector('#behavior-merge-gap')).toBeNull()
    expect(wrapper.element.querySelector('#behavior-pair-window')).not.toBeNull()
    expect(wrapper.element.querySelector('#behavior-group-gap')).not.toBeNull()
    kind.value = 'continuous'
    kind.dispatchEvent(new Event('change', { bubbles: true }))
    await flushPromises()
    setInput(wrapper.element.querySelector('#behavior-name'), '练琴')
    setInput(wrapper.element.querySelector('#behavior-evidence'), '人物坐在钢琴前弹奏')
    setInput(wrapper.element.querySelector('#behavior-merge-gap'), '45')
    submitForm(wrapper)
    await flushPromises()

    const [url, options] = fetchMock.mock.calls[1]
    expect(url).toBe('/behaviors')
    expect(options.method).toBe('POST')
    expect(JSON.parse(options.body)).toMatchObject({
      name: '练琴', kind: 'continuous', evidence_prompt: '人物坐在钢琴前弹奏',
      merge_gap_seconds: 45, pair_window_seconds: 60, group_gap_seconds: 120,
    })
    expect(wrapper.element.textContent).toContain('练琴')
    expect(wrapper.element.querySelector('.behavior-form')).toBeNull()
    expect(changed).toHaveBeenCalledWith(created)
    wrapper.unmount()
  })

  it('编辑回显所有规则，保存失败时保留输入并展示服务端错误', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response([behavior()]))
      .mockResolvedValueOnce(response({ detail: '模型服务暂不可用' }, false, 500))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    clickButton(wrapper.element, '编辑')
    await flushPromises()

    expect(wrapper.element.querySelector('#behavior-name').value).toBe('写作业')
    expect(wrapper.element.querySelector('#behavior-evidence').value).toBe('人物正在书桌前书写')
    expect(wrapper.element.querySelector('#behavior-exclusions').value).toBe('仅坐着不算')
    openAdvancedRules(wrapper.element)
    await flushPromises()
    expect(wrapper.element.querySelector('#behavior-merge-gap').value).toBe('30')
    setInput(wrapper.element.querySelector('#behavior-name'), '认真写作业')
    submitForm(wrapper)
    await flushPromises()

    expect(fetchMock.mock.calls[1][0]).toBe('/behaviors/behavior-1')
    expect(fetchMock.mock.calls[1][1].method).toBe('PUT')
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('模型服务暂不可用')
    expect(wrapper.element.querySelector('#behavior-name').value).toBe('认真写作业')
    expect(wrapper.element.querySelector('.behavior-form')).not.toBeNull()
    wrapper.unmount()
  })

  it('复制、停用和删除均有明确请求，历史冲突提示只能停用', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response([behavior()]))
      .mockResolvedValueOnce(response(behavior({ id: 'copy-1', name: '写作业 副本' }), true, 201))
      .mockResolvedValueOnce(response(behavior({ enabled: false })))
      .mockResolvedValueOnce(response({ detail: '已有历史，只能停用' }, false, 409))
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(true))
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()

    clickButton(wrapper.element, '复制')
    await flushPromises()
    clickButton(wrapper.element, '停用')
    await flushPromises()
    clickButton(wrapper.element, '删除')
    await flushPromises()

    expect(fetchMock.mock.calls.slice(1).map(([url, options]) => [url, options.method])).toEqual([
      ['/behaviors/behavior-1/copy', 'POST'],
      ['/behaviors/behavior-1/disable', 'POST'],
      ['/behaviors/behavior-1', 'DELETE'],
    ])
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('已有历史，只能停用')
    wrapper.unmount()
  })

  it('已停用行为可直接启用，并更新状态、操作和成功提示', async () => {
    const disabled = behavior({ enabled: false, default_selected: false })
    const enabled = behavior({ enabled: true, default_selected: false })
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response([disabled]))
      .mockResolvedValueOnce(response(enabled))
    vi.stubGlobal('fetch', fetchMock)
    const changed = vi.fn()
    const wrapper = mount(BehaviorManagementPage, { onChanged: changed })
    await flushPromises()

    const row = wrapper.element.querySelector('tbody tr')
    expect(row.textContent).toContain('已停用')
    expect([...row.querySelectorAll('button')].some((button) => button.textContent.trim() === '启用')).toBe(true)
    expect([...row.querySelectorAll('button')].some((button) => button.textContent.trim() === '停用')).toBe(false)

    clickButton(wrapper.element, '启用')
    await flushPromises()

    expect(fetchMock.mock.calls[1][0]).toBe('/behaviors/behavior-1/enable')
    expect(fetchMock.mock.calls[1][1].method).toBe('POST')
    expect(row.textContent).toContain('已启用')
    expect([...row.querySelectorAll('button')].some((button) => button.textContent.trim() === '停用')).toBe(true)
    expect([...row.querySelectorAll('button')].some((button) => button.textContent.trim() === '启用')).toBe(false)
    expect(wrapper.element.querySelector('[role="status"]').textContent).toContain('已启用；可用于新会话。')
    expect(changed).toHaveBeenCalledWith(enabled)
    wrapper.unmount()
  })

  it('启用失败时保留停用状态和操作并展示服务端错误', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response([behavior({ enabled: false, default_selected: false })]))
      .mockResolvedValueOnce(response({ detail: '启用失败，请重试' }, false, 500))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()

    clickButton(wrapper.element, '启用')
    await flushPromises()

    const row = wrapper.element.querySelector('tbody tr')
    expect(row.textContent).toContain('已停用')
    expect([...row.querySelectorAll('button')].some((button) => button.textContent.trim() === '启用')).toBe(true)
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('启用失败，请重试')
    wrapper.unmount()
  })

  it('启用请求期间禁用当前行的冲突操作，完成后恢复', async () => {
    let resolveEnable
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response([behavior({ enabled: false, default_selected: false })]))
      .mockImplementationOnce(() => new Promise((resolve) => {
        resolveEnable = () => resolve(response(behavior({ enabled: true, default_selected: false })))
      }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()

    clickButton(wrapper.element, '启用')
    await flushPromises()

    const row = wrapper.element.querySelector('tbody tr')
    const rowButtons = [...row.querySelectorAll('button')]
    expect(rowButtons).toHaveLength(4)
    const toggle = rowButtons.find((button) => button.textContent.trim() === '启用')
    for (const button of rowButtons.filter((item) => item !== toggle)) expect(button.disabled).toBe(true)
    expect(toggle.disabled).toBe(false)
    expect(toggle.getAttribute('aria-disabled')).toBe('true')
    toggle.click()
    rowButtons.find((button) => button.textContent.trim() === '编辑').click()
    await flushPromises()
    expect(wrapper.element.querySelector('.behavior-form')).toBeNull()
    expect(fetchMock).toHaveBeenCalledTimes(2)

    resolveEnable()
    await flushPromises()
    for (const button of row.querySelectorAll('button')) expect(button.disabled).toBe(false)
    expect(toggle.getAttribute('aria-disabled')).toBe('false')
    wrapper.unmount()
  })

  it('启用成功后保持状态切换按钮的键盘焦点', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response([behavior({ enabled: false, default_selected: false })]))
      .mockResolvedValueOnce(response(behavior({ enabled: true, default_selected: false })))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()

    const enable = [...wrapper.element.querySelectorAll('button')]
      .find((button) => button.textContent.trim() === '启用')
    enable.focus()
    enable.click()
    await flushPromises()

    const disable = [...wrapper.element.querySelectorAll('button')]
      .find((button) => button.textContent.trim() === '停用')
    expect(document.activeElement).toBe(disable)
    wrapper.unmount()
  })

  it('高级规则在新增和默认编辑时折叠，非默认编辑自动展开并划分为四组', async () => {
    const custom = behavior({ id: 'behavior-2', name: '阅读', merge_gap_seconds: 45 })
    const fetchMock = vi.fn().mockResolvedValue(response([behavior(), custom]))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()

    const rows = wrapper.element.querySelectorAll('tbody tr')
    clickButton(wrapper.element, '编辑', rows[0])
    await flushPromises()
    expect(wrapper.element.querySelector('.behavior-rules')?.open).toBe(false)
    expect([...wrapper.element.querySelectorAll('.behavior-form-section-title')].map((item) => item.textContent.trim())).toEqual([
      '基本定义', '模型判断', '事件规则（高级）', '使用与汇总',
    ])
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()

    clickButton(wrapper.element, '新增行为')
    await flushPromises()
    expect(wrapper.element.querySelector('.behavior-rules')?.open).toBe(false)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()

    clickButton(wrapper.element, '编辑', rows[1])
    await flushPromises()
    expect(wrapper.element.querySelector('.behavior-rules')?.open).toBe(true)
    expect(wrapper.element.querySelector('#behavior-merge-gap').value).toBe('45')
    wrapper.unmount()
  })

  it('高级规则折叠时不渲染隐藏字段，展开后仍可编辑', async () => {
    const fetchMock = vi.fn().mockResolvedValue(response([behavior()]))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    clickButton(wrapper.element, '新增行为')
    await flushPromises()

    const details = wrapper.element.querySelector('.behavior-rules')
    expect(details?.open).toBe(false)
    expect(details?.querySelector('#behavior-merge-gap')).toBeNull()

    openAdvancedRules(wrapper.element)
    await flushPromises()
    setInput(wrapper.element.querySelector('#behavior-merge-gap'), '45')
    expect(wrapper.element.querySelector('#behavior-merge-gap').value).toBe('45')
    wrapper.unmount()
  })

  it('编辑弹窗使用固定遮罩并将 Tab 焦点限制在弹窗内', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response([behavior()]))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    clickButton(wrapper.element, '新增行为')
    await flushPromises()

    expect(wrapper.element.querySelector('.modal-backdrop .configuration-modal[role="dialog"]')).not.toBeNull()
    expect(document.activeElement.id).toBe('behavior-name')
    const dialog = wrapper.element.querySelector('[role="dialog"]')
    const save = [...dialog.querySelectorAll('button')].find((button) => button.textContent.trim() === '保存行为')
    save.focus()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement.id).toBe('behavior-name')
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(save)
    wrapper.unmount()
  })

  it('Escape 关闭弹窗并恢复触发按钮焦点', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response([behavior()]))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    const add = wrapper.element.querySelector('#add-behavior')
    add.focus()
    add.click()
    await flushPromises()
    expect(document.activeElement.id).toBe('behavior-name')

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(wrapper.element.querySelector('[role="dialog"]')).toBeNull()
    expect(document.activeElement).toBe(add)
    wrapper.unmount()
  })

  it('空名称、空证据和非法参数不会发送保存请求', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response([behavior()]))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    clickButton(wrapper.element, '新增行为')
    await flushPromises()

    submitForm(wrapper)
    await flushPromises()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('请填写行为名称')
    setInput(wrapper.element.querySelector('#behavior-name'), '阅读')
    submitForm(wrapper)
    await flushPromises()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('请填写判断依据')
    setInput(wrapper.element.querySelector('#behavior-evidence'), '人物正在阅读书籍')
    openAdvancedRules(wrapper.element)
    await flushPromises()
    setInput(wrapper.element.querySelector('#behavior-merge-gap'), '301')
    submitForm(wrapper)
    await flushPromises()

    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('0～300')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('取消删除时不发送请求', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response([behavior()]))
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(false))
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    clickButton(wrapper.element, '删除')
    await flushPromises()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  async function openNewBehaviorForm(wrapper) {
    clickButton(wrapper.element, '新增行为')
    await flushPromises()
    setInput(wrapper.element.querySelector('#behavior-name'), '看电视')
    setInput(wrapper.element.querySelector('#behavior-evidence'), '人物坐在沙发上面向电视')
  }

  function postedBody(fetchMock) {
    const call = fetchMock.mock.calls.find(([, options]) => options?.method === 'POST')
    expect(call, '未发出 POST 请求').toBeTruthy()
    return JSON.parse(call[1].body)
  }

  it('提交行为时包含采样策略和展示标签', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response([]))
      .mockResolvedValueOnce(response(behavior({ id: 'b1', name: '看电视' }), true, 201))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    await openNewBehaviorForm(wrapper)
    openAdvancedRules(wrapper.element)
    await flushPromises()
    setInput(wrapper.element.querySelector('#behavior-segment'), '15')
    setInput(wrapper.element.querySelector('#behavior-fps'), '1')
    setInput(wrapper.element.querySelector('#behavior-max-segment'), '300')
    setInput(wrapper.element.querySelector('#behavior-display-label'), '在看电视')
    submitForm(wrapper)
    await flushPromises()

    const body = postedBody(fetchMock)
    expect(body.sampling_policy).toEqual({ segment_seconds: 15, fps: 1, max_segment_seconds: 300 })
    expect(body.display_label).toBe('在看电视')
    wrapper.unmount()
  })

  it('短时事件固定最大分段等于分段且不显示最大分段输入', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response([]))
      .mockResolvedValueOnce(response(behavior({ id: 'b2', kind: 'instant' }), true, 201))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    await openNewBehaviorForm(wrapper)
    const kind = wrapper.element.querySelector('#behavior-kind')
    kind.value = 'instant'
    kind.dispatchEvent(new Event('change', { bubbles: true }))
    openAdvancedRules(wrapper.element)
    await flushPromises()
    expect(wrapper.element.querySelector('#behavior-max-segment')).toBeNull()
    setInput(wrapper.element.querySelector('#behavior-segment'), '5')
    submitForm(wrapper)
    await flushPromises()

    const body = postedBody(fetchMock)
    expect(body.sampling_policy).toEqual({ segment_seconds: 5, fps: 1, max_segment_seconds: 5 })
    wrapper.unmount()
  })

  it('开放兜底隐藏不适用字段并保留完整提交规则', async () => {
    const existing = behavior({
      id: 'b-open', name: '其他', kind: 'open_catchall', display_label: '其他',
      merge_gap_seconds: 45, pair_window_seconds: 70, group_gap_seconds: 130,
      sampling_policy: { segment_seconds: 12, fps: 0.5, max_segment_seconds: 300 },
    })
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response([existing]))
      .mockResolvedValueOnce(response(existing))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    clickButton(wrapper.element, '编辑')
    await flushPromises()
    openAdvancedRules(wrapper.element)
    await flushPromises()

    expect(wrapper.element.querySelector('#behavior-display-label')).toBeNull()
    expect(wrapper.element.querySelector('#behavior-pair-window')).toBeNull()
    expect(wrapper.element.querySelector('#behavior-group-gap')).toBeNull()
    expect(wrapper.element.querySelector('#behavior-max-segment')).toBeNull()
    expect(wrapper.element.querySelector('#behavior-merge-gap').value).toBe('45')
    expect(wrapper.element.querySelector('#behavior-segment').value).toBe('12')
    expect(wrapper.element.querySelector('#behavior-fps').value).toBe('0.5')
    submitForm(wrapper)
    await flushPromises()

    const body = JSON.parse(fetchMock.mock.calls[1][1].body)
    expect(body.merge_gap_seconds).toBe(45)
    expect(body.pair_window_seconds).toBe(70)
    expect(body.group_gap_seconds).toBe(130)
    expect(body.sampling_policy).toEqual({ segment_seconds: 12, fps: 0.5, max_segment_seconds: 12 })
    wrapper.unmount()
  })

  it('未列出活动类型默认展示标签为其他', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response([]))
      .mockResolvedValueOnce(response(behavior({ id: 'b3', kind: 'open_catchall' }), true, 201))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    await openNewBehaviorForm(wrapper)
    const kind = wrapper.element.querySelector('#behavior-kind')
    expect([...kind.options].some((option) => option.value === 'open_catchall')).toBe(true)
    kind.value = 'open_catchall'
    kind.dispatchEvent(new Event('change', { bubbles: true }))
    await flushPromises()
    submitForm(wrapper)
    await flushPromises()

    const body = postedBody(fetchMock)
    expect(body.kind).toBe('open_catchall')
    expect(body.display_label).toBe('其他')
    wrapper.unmount()
  })

  it('最大分段小于分段时不发送保存请求', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response([]))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(BehaviorManagementPage)
    await flushPromises()
    await openNewBehaviorForm(wrapper)
    openAdvancedRules(wrapper.element)
    await flushPromises()
    setInput(wrapper.element.querySelector('#behavior-segment'), '10')
    setInput(wrapper.element.querySelector('#behavior-max-segment'), '5')
    submitForm(wrapper)
    await flushPromises()

    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('最大分段')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})
