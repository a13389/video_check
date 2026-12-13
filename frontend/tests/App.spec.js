import { nextTick } from 'vue'
import App from '../src/App.vue'
import { flushPromises, mount } from './testUtils'

function dailyBehaviors() {
  return [
    { id: 'behavior-homework', name: '写作业', enabled: true },
    { id: 'behavior-eating', name: '吃饭', enabled: true },
    { id: 'behavior-watching-tv', name: '看电视', enabled: true },
    { id: 'behavior-delivery', name: '疑似物品送达', enabled: true },
    { id: 'behavior-sleeping', name: '睡觉', enabled: true },
    { id: 'behavior-takeout', name: '取外卖', enabled: true },
    { id: 'behavior-phone-call', name: '打电话', enabled: true },
    { id: 'behavior-open-catchall', name: '其他', enabled: true },
  ]
}

const report = {
  video: 'fall.mp4',
  behavior: '有人摔倒',
  provider: 'dashscope',
  model: 'qwen3-vl-plus',
  total_segments: 1,
  hits: [{ start: 0, end: 15, found: true, confidence: 'high', evidence: '有人倒地' }],
  hit_time_ranges: ['0-15s'],
  all_segments: [
    { start: 0, end: 15, found: true, confidence: 'high', evidence: '有人倒地' },
  ],
}

const timelineBehavior = {
  id: 'behavior-1', name: '写作业', kind: 'continuous', version: 1,
  evidence_prompt: '正在书写', exclusions: '', enabled: true,
  default_selected: true, include_daily_summary: true,
  merge_gap_seconds: 30, pair_window_seconds: 60, group_gap_seconds: 120,
  validation_status: 'unverified',
}

function timelineSession(status = 'running') {
  return {
    id: 'session-1', status, behaviors: [timelineBehavior], observations: [], events: [], evidence: [],
    unknown_intervals: [], evidence_errors: {}, started_at: '2026-12-05T00:00:00+00:00',
    timezone: 'Asia/Shanghai',
  }
}

function response(payload, ok = true, status = 200) {
  return { ok, status, json: async () => payload }
}

async function settleTimeline() {
  for (let index = 0; index < 12; index += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

function navigationButton(wrapper, text) {
  return [...wrapper.element.querySelectorAll('.main-nav button')]
    .find((button) => button.textContent.includes(text))
}

function mockTimelineCamera() {
  const track = { stop: vi.fn(), addEventListener: vi.fn() }
  const stream = { getTracks: () => [track], getVideoTracks: () => [track] }
  vi.stubGlobal('navigator', {
    mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(stream) },
  })
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() })
  vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((callback) => {
    callback(new Blob(['jpeg'], { type: 'image/jpeg' }))
  })
  return track
}

async function startTimeline(wrapper, captureFrames = false) {
  await settleTimeline()
  navigationButton(wrapper, '家庭时间线').click()
  await settleTimeline()
  if (captureFrames) {
    const video = wrapper.element.querySelector('video')
    Object.defineProperties(video, {
      readyState: { value: 2, configurable: true },
      videoWidth: { value: 1280, configurable: true },
      videoHeight: { value: 720, configurable: true },
    })
  }
  const startButton = [...wrapper.element.querySelectorAll('button')]
    .find((button) => button.textContent.trim() === '开始时间线检测')
  startButton.click()
  for (let index = 0; index < 6; index += 1) {
    await settleTimeline()
    const running = [...wrapper.element.querySelectorAll('button')]
      .some((button) => button.textContent.trim() === '停止并完成会话')
    if (running) return
  }
  throw new Error('家庭时间线未能进入运行状态')
}

async function startDailyCamera(wrapper) {
  await settleTimeline()
  localStorage.clear()
  navigationButton(wrapper, '全天时间线').click()
  await settleTimeline()
  const modeButton = [...wrapper.element.querySelectorAll('.daily-mode-switch button')]
    .find((button) => button.textContent.trim() === '本机摄像头')
  modeButton.click()
  await settleTimeline()
  const video = wrapper.element.querySelector('.daily-camera-preview')
  Object.defineProperties(video, {
    readyState: { value: 2, configurable: true },
    videoWidth: { value: 1280, configurable: true },
    videoHeight: { value: 720, configurable: true },
  })
  const startButton = [...wrapper.element.querySelectorAll('button')]
    .find((button) => button.textContent.trim() === '开始检测')
  startButton.click()
  for (let index = 0; index < 6; index += 1) {
    await settleTimeline()
    const running = [...wrapper.element.querySelectorAll('button')]
      .some((button) => button.textContent.trim() === '停止')
    if (running) return
  }
  throw new Error('全天时间线摄像头未能进入运行状态')
}

async function chooseVideo(wrapper) {
  const input = wrapper.element.querySelector('input[type="file"]')
  const file = new File(['fake-video'], 'fall.mp4', { type: 'video/mp4' })
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  await nextTick()
}

async function submit(wrapper) {
  wrapper.element.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await flushPromises()
}

describe('App', () => {
  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => 'blob:preview')
    URL.revokeObjectURL = vi.fn()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    document.body.style.overflow = ''
    window.innerWidth = 1024
  })

  it('上传视频和参数并渲染返回报告', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'ok' }))
      .mockResolvedValueOnce(response(report))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()

    await chooseVideo(wrapper)
    expect(wrapper.element.textContent).toContain('fall.mp4')
    await submit(wrapper)

    expect(fetchMock).toHaveBeenCalledTimes(2)
    const [url, options] = fetchMock.mock.calls[1]
    expect(url).toBe('/detect')
    expect(options.method).toBe('POST')
    expect(options.body.get('behavior')).toBe('有人摔倒')
    expect(options.body.get('provider')).toBeNull()
    expect(options.body.get('model')).toBeNull()
    expect(options.body.get('segment')).toBe('15')
    expect(options.body.get('video').name).toBe('fall.mp4')
    expect(wrapper.element.textContent).toContain('检出 1 个相关片段')
    expect(wrapper.element.textContent).toContain('有人倒地')
    wrapper.unmount()
  })

  it('可切换到独立模型配置页面', async () => {
    const settings = {
      provider: 'dashscope',
      model: 'qwen3-vl-plus',
      has_api_key: false,
      providers: {
        dashscope: { model: 'qwen3-vl-plus', has_api_key: false },
        gemini: { model: 'gemini-flash-latest', has_api_key: false },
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
      ],
    }
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'ok' }))
      .mockResolvedValueOnce(response(settings))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()

    const settingsButton = Array.from(wrapper.element.querySelectorAll('.main-nav button'))
      .find((button) => button.textContent.includes('模型配置'))
    settingsButton.click()
    await flushPromises()

    expect(wrapper.element.textContent).toContain('模型服务配置')
    expect(wrapper.element.querySelector('#add-configuration')).not.toBeNull()
    expect(wrapper.element.querySelector('.configuration-table').textContent).toContain('qwen3-vl-plus')
    expect(wrapper.element.querySelector('#behavior')).toBeNull()
    expect(fetchMock.mock.calls[1][0]).toBe('/settings')
    wrapper.unmount()
  })

  it('可切换到行为管理页面且保留原检测入口', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'ok' }))
      .mockResolvedValueOnce(response([]))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()

    const behaviorButton = Array.from(wrapper.element.querySelectorAll('.main-nav button'))
      .find((button) => button.textContent.includes('行为管理'))
    expect(behaviorButton).toBeTruthy()
    behaviorButton.click()
    await flushPromises()

    expect(wrapper.element.textContent).toContain('自定义行为')
    expect(fetchMock.mock.calls[1][0]).toBe('/behaviors?include_inactive=true')
    const clickBack = Array.from(wrapper.element.querySelectorAll('button'))
      .find((button) => button.textContent.includes('返回检测'))
    clickBack.click()
    await flushPromises()
    expect(wrapper.element.querySelector('#behavior')).not.toBeNull()
    wrapper.unmount()
  })

  it('可进入家庭时间线且不会在导航时申请摄像头权限', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'ok' }))
      .mockResolvedValueOnce(response([]))
    const getUserMedia = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } })
    const wrapper = mount(App)
    await flushPromises()

    const timelineButton = Array.from(wrapper.element.querySelectorAll('.main-nav button'))
      .find((button) => button.textContent.includes('家庭时间线'))
    expect(timelineButton).toBeTruthy()
    timelineButton.click()
    await flushPromises()

    expect(wrapper.element.textContent).toContain('家庭行为时间线')
    expect(getUserMedia).not.toHaveBeenCalled()
    expect(fetchMock.mock.calls[1][0]).toContain('/behaviors')
    wrapper.unmount()
  })

  it('navigates to daily activity page', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response({ status: 'ok' })))
    localStorage.clear()
    const wrapper = mount(App)
    await flushPromises()

    const menu = wrapper.element.querySelector('#navigation-menu')
    menu.click()
    await flushPromises()

    const dailyButton = navigationButton(wrapper, '全天时间线')
    expect(dailyButton).toBeTruthy()
    dailyButton.click()
    await flushPromises()

    expect(wrapper.element.textContent).toContain('全天活动摘要')
    wrapper.unmount()
    localStorage.clear()
  })

  it('可进入历史时间线页面', async () => {
    const fetchMock = vi.fn().mockImplementation((url) => {
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/timeline/sessions?')) return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()
    const historyButton = Array.from(wrapper.element.querySelectorAll('.main-nav button'))
      .find((button) => button.textContent.includes('历史时间线'))
    expect(historyButton).toBeTruthy()
    historyButton.click()
    await flushPromises()
    expect(wrapper.element.querySelector('.timeline-history-page')).not.toBeNull()
    expect(wrapper.element.textContent).toContain('自动保留设置')
    wrapper.unmount()
  })

  it('未选择视频时给出明确错误且不发送检测请求', async () => {
    const fetchMock = vi.fn().mockResolvedValue(response({ status: 'ok' }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()

    await submit(wrapper)

    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('请先选择需要检测的视频')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('切换到摄像头后仅在主动提交时申请权限', async () => {
    const fetchMock = vi.fn().mockResolvedValue(response({ status: 'ok' }))
    vi.stubGlobal('fetch', fetchMock)
    const getUserMedia = vi.fn().mockRejectedValue(new DOMException('denied', 'NotAllowedError'))
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } })
    const wrapper = mount(App)
    await flushPromises()

    expect(getUserMedia).not.toHaveBeenCalled()
    const cameraButton = Array.from(wrapper.element.querySelectorAll('.source-switch button'))
      .find((button) => button.textContent.includes('本机摄像头'))
    cameraButton.click()
    await flushPromises()

    expect(wrapper.element.querySelector('input[type="file"]')).toBeNull()
    expect(wrapper.element.textContent).toContain('本机摄像头预览')
    expect(getUserMedia).not.toHaveBeenCalled()

    await submit(wrapper)
    expect(getUserMedia).toHaveBeenCalledWith({ video: true, audio: false })
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('摄像头权限被拒绝')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('六个主导航位于左侧栏，页面和页脚位于右侧内容区', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response({ status: 'ok' })))
    const wrapper = mount(App)
    await flushPromises()

    const sidebar = wrapper.element.querySelector('aside#primary-sidebar')
    const content = wrapper.element.querySelector('.app-content')
    expect(sidebar).not.toBeNull()
    expect([...sidebar.querySelectorAll('.main-nav button')].map((button) => button.textContent.trim())).toEqual([
      '视频检测', '家庭时间线', '全天时间线', '历史时间线', '行为管理', '模型配置',
    ])
    expect(content.querySelector('main.page-container')).not.toBeNull()
    expect(content.querySelector('footer.site-footer')).not.toBeNull()
    const children = [...wrapper.element.querySelector('.app-shell').children]
    expect(children.indexOf(sidebar)).toBeLessThan(children.indexOf(content))
    const menu = wrapper.element.querySelector('#navigation-menu')
    expect(menu.getAttribute('aria-controls')).toBe('primary-sidebar')
    expect(menu.getAttribute('aria-expanded')).toBe('false')
    wrapper.unmount()
  })

  it('抽屉圈定焦点，Escape 关闭并恢复菜单焦点和原滚动状态', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response({ status: 'ok' })))
    document.body.style.overflow = 'scroll'
    const wrapper = mount(App)
    await flushPromises()
    const menu = wrapper.element.querySelector('#navigation-menu')
    menu.focus()
    menu.click()
    await flushPromises()

    const sidebar = wrapper.element.querySelector('#primary-sidebar')
    expect(menu.getAttribute('aria-expanded')).toBe('true')
    expect(sidebar.classList.contains('is-open')).toBe(true)
    expect(document.body.style.overflow).toBe('hidden')
    expect(document.activeElement.id).toBe('navigation-close')
    const focusable = [...sidebar.querySelectorAll('a[href], button:not(:disabled)')]
    const first = focusable[0]
    const last = focusable[focusable.length - 1]
    last.focus()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(first)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(last)

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    await flushPromises()
    expect(menu.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(menu)
    expect(document.body.style.overflow).toBe('scroll')
    wrapper.unmount()
  })

  it('遮罩和导航项都会关闭抽屉', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'ok' }))
      .mockResolvedValueOnce(response([]))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()
    const menu = wrapper.element.querySelector('#navigation-menu')

    menu.click()
    await flushPromises()
    wrapper.element.querySelector('.navigation-backdrop').click()
    await flushPromises()
    expect(menu.getAttribute('aria-expanded')).toBe('false')

    menu.click()
    await flushPromises()
    const behaviorButton = [...wrapper.element.querySelectorAll('.main-nav button')]
      .find((button) => button.textContent.includes('行为管理'))
    behaviorButton.click()
    await flushPromises()
    expect(menu.getAttribute('aria-expanded')).toBe('false')
    expect(wrapper.element.textContent).toContain('自定义行为')
    expect(document.body.style.overflow).toBe('')
    wrapper.unmount()
  })

  it('切换到桌面宽度和卸载组件都会清理抽屉滚动锁', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response({ status: 'ok' })))
    const wrapper = mount(App)
    await flushPromises()
    const menu = wrapper.element.querySelector('#navigation-menu')

    menu.click()
    await flushPromises()
    window.innerWidth = 1200
    window.dispatchEvent(new Event('resize'))
    await flushPromises()
    expect(menu.getAttribute('aria-expanded')).toBe('false')
    expect(document.body.style.overflow).toBe('')

    window.innerWidth = 390
    menu.click()
    await flushPromises()
    expect(document.body.style.overflow).toBe('hidden')
    wrapper.unmount()
    expect(document.body.style.overflow).toBe('')
  })

  it('页面弹窗打开时侧栏和移动顶栏不可交互，关闭后恢复', async () => {
    const behavior = {
      id: 'b1', name: '写作业', kind: 'continuous', evidence_prompt: '正在书写', exclusions: '',
      enabled: true, default_selected: true, include_daily_summary: true,
      merge_gap_seconds: 30, pair_window_seconds: 60, group_gap_seconds: 120,
      validation_status: 'unverified', version: 1,
    }
    const settings = {
      provider: 'dashscope', model: 'qwen3-vl-plus', has_api_key: false,
      providers: {}, configurations: [],
    }
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'ok' }))
      .mockResolvedValueOnce(response([behavior]))
      .mockResolvedValueOnce(response(settings))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()
    const sidebar = wrapper.element.querySelector('#primary-sidebar')
    const mobileHeader = wrapper.element.querySelector('.mobile-header')

    const behaviorButton = [...sidebar.querySelectorAll('.main-nav button')]
      .find((button) => button.textContent.includes('行为管理'))
    behaviorButton.click()
    await flushPromises()
    wrapper.element.querySelector('tbody tr button').click()
    await flushPromises()
    expect(wrapper.element.querySelector('[aria-modal="true"]')).not.toBeNull()
    expect(sidebar.hasAttribute('inert')).toBe(true)
    expect(mobileHeader.hasAttribute('inert')).toBe(true)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(sidebar.hasAttribute('inert')).toBe(false)
    expect(mobileHeader.hasAttribute('inert')).toBe(false)

    const settingsButton = [...sidebar.querySelectorAll('.main-nav button')]
      .find((button) => button.textContent.includes('模型配置'))
    settingsButton.click()
    await flushPromises()
    wrapper.element.querySelector('#add-configuration').click()
    await flushPromises()
    expect(sidebar.hasAttribute('inert')).toBe(true)
    expect(mobileHeader.hasAttribute('inert')).toBe(true)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(sidebar.hasAttribute('inert')).toBe(false)
    wrapper.unmount()
  })

  it('导航离开运行中的家庭时间线时等待 stop、在途请求和 finish 完成后才切换', async () => {
    vi.useFakeTimers()
    mockTimelineCamera()
    const segmentResolvers = []
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/behaviors')) return Promise.resolve(response([timelineBehavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(timelineSession(), true, 201))
      if (url.endsWith('/segments')) return new Promise((resolve) => { segmentResolvers.push(resolve) })
      if (url.endsWith('/stop') || url.endsWith('/skipped')) {
        return Promise.resolve(response(timelineSession('stopping')))
      }
      if (url.endsWith('/finish')) return Promise.resolve(response(timelineSession('completed')))
      if (url.startsWith('/timeline/sessions?')) {
        return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      }
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await startTimeline(wrapper, true)
    await vi.advanceTimersByTimeAsync(15000)
    await settleTimeline()
    expect(calls.map(([url]) => url)).toContain('/timeline/sessions/session-1/segments')

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()

    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.some(([url]) => url.endsWith('/finish'))).toBe(false)
    expect(wrapper.element.querySelector('.timeline-detection-page')).not.toBeNull()
    expect(wrapper.element.querySelector('.timeline-history-page')).toBeNull()

    segmentResolvers.splice(0).forEach((resolve) => resolve(response(timelineSession('stopping'))))
    await settleTimeline()

    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(wrapper.element.querySelector('.timeline-detection-page')).toBeNull()
    expect(wrapper.element.querySelector('.timeline-history-page')).not.toBeNull()
    wrapper.unmount()
  })

  it('导航收尾 finish 未决时停留原页并防止重复导航', async () => {
    vi.useFakeTimers()
    mockTimelineCamera()
    let resolveFinish
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/behaviors')) return Promise.resolve(response([timelineBehavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(timelineSession(), true, 201))
      if (url.endsWith('/stop')) return Promise.resolve(response(timelineSession('stopping')))
      if (url.endsWith('/finish')) return new Promise((resolve) => { resolveFinish = resolve })
      if (url.startsWith('/timeline/sessions?')) {
        return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      }
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await startTimeline(wrapper)

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(wrapper.element.querySelector('.timeline-detection-page')).not.toBeNull()
    expect(wrapper.element.querySelector('.timeline-history-page')).toBeNull()

    navigationButton(wrapper, '历史时间线').click()
    navigationButton(wrapper, '行为管理').click()
    await settleTimeline()
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(wrapper.element.textContent).not.toContain('自定义行为')

    resolveFinish(response(timelineSession('completed')))
    await settleTimeline()
    expect(wrapper.element.querySelector('.timeline-history-page')).not.toBeNull()
    wrapper.unmount()
  })

  it('导航收尾 finish 失败时停留家庭时间线并显示错误', async () => {
    vi.useFakeTimers()
    mockTimelineCamera()
    const fetchMock = vi.fn().mockImplementation((url) => {
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/behaviors')) return Promise.resolve(response([timelineBehavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(timelineSession(), true, 201))
      if (url.endsWith('/stop')) return Promise.resolve(response(timelineSession('stopping')))
      if (url.endsWith('/finish')) {
        return Promise.resolve(response({ detail: 'finish 失败，请重试' }, false, 500))
      }
      if (url.startsWith('/timeline/sessions?')) {
        return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      }
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await startTimeline(wrapper)
    const timelineElement = wrapper.element.querySelector('.timeline-detection-page')

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()

    expect(wrapper.element.querySelector('.timeline-detection-page')).toBe(timelineElement)
    expect(wrapper.element.querySelector('.timeline-history-page')).toBeNull()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('finish 失败，请重试')
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    wrapper.unmount()
  })

  it('导航收尾失败后再次导航会保留成功 stop 并重试 finish', async () => {
    vi.useFakeTimers()
    mockTimelineCamera()
    const calls = []
    let finishAttempts = 0
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/behaviors')) return Promise.resolve(response([timelineBehavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(timelineSession(), true, 201))
      if (url.endsWith('/stop')) return Promise.resolve(response(timelineSession('stopping')))
      if (url.endsWith('/finish')) {
        finishAttempts += 1
        return Promise.resolve(finishAttempts === 1
          ? response({ detail: '第一次 finish 失败' }, false, 500)
          : response(timelineSession('completed')))
      }
      if (url.startsWith('/timeline/sessions?')) {
        return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      }
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await startTimeline(wrapper)

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()
    expect(wrapper.element.querySelector('.timeline-detection-page')).not.toBeNull()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('第一次 finish 失败')
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()

    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(2)
    expect(wrapper.element.querySelector('.timeline-history-page')).not.toBeNull()
    wrapper.unmount()
  })

  it('延迟 stop 失败但 finish 已完成时导航直接离开且不重复收尾', async () => {
    vi.useFakeTimers()
    mockTimelineCamera()
    let resolveCreate
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/behaviors')) return Promise.resolve(response([timelineBehavior]))
      if (url === '/timeline/sessions') return new Promise((resolve) => { resolveCreate = resolve })
      if (url.endsWith('/stop')) {
        return Promise.resolve(response({ detail: 'stop 响应丢失' }, false, 500))
      }
      if (url.endsWith('/finish')) return Promise.resolve(response(timelineSession('completed')))
      if (url.startsWith('/timeline/sessions?')) {
        return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      }
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await settleTimeline()
    navigationButton(wrapper, '家庭时间线').click()
    await settleTimeline()
    const startButton = [...wrapper.element.querySelectorAll('button')]
      .find((button) => button.textContent.trim() === '开始时间线检测')
    startButton.click()
    await settleTimeline()

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()
    resolveCreate(response(timelineSession(), true, 201))
    await settleTimeline()

    expect(wrapper.element.querySelector('.timeline-history-page')).not.toBeNull()
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    wrapper.unmount()
  })

  it('手动 stop 未决时导航共享同一次收尾，不重复 stop 或 finish', async () => {
    vi.useFakeTimers()
    mockTimelineCamera()
    const calls = []
    let resolveStop
    const pendingStop = new Promise((resolve) => { resolveStop = resolve })
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/behaviors')) return Promise.resolve(response([timelineBehavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(timelineSession(), true, 201))
      if (url.endsWith('/stop')) return pendingStop
      if (url.endsWith('/finish')) return Promise.resolve(response(timelineSession('completed')))
      if (url.startsWith('/timeline/sessions?')) {
        return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      }
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await startTimeline(wrapper)

    const manualStop = [...wrapper.element.querySelectorAll('button')]
      .find((button) => button.textContent.trim() === '停止并完成会话')
    manualStop.click()
    await settleTimeline()
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.some(([url]) => url.endsWith('/finish'))).toBe(false)
    expect(wrapper.element.querySelector('.timeline-detection-page')).not.toBeNull()

    resolveStop(response(timelineSession('stopping')))
    await settleTimeline()
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(wrapper.element.querySelector('.timeline-history-page')).not.toBeNull()
    wrapper.unmount()
  })

  it('导航离开运行中的全天时间线时等待 stop、在途请求和 finish 完成后才切换', async () => {
    vi.useFakeTimers()
    mockTimelineCamera()
    const segmentResolvers = []
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/behaviors')) return Promise.resolve(response(dailyBehaviors()))
      if (url === '/timeline/sessions') return Promise.resolve(response(timelineSession(), true, 201))
      if (url === '/timeline/daily/camera/segment') {
        return new Promise((resolve) => { segmentResolvers.push(resolve) })
      }
      if (url.endsWith('/stop') || url.endsWith('/skipped')) {
        return Promise.resolve(response(timelineSession('stopping')))
      }
      if (url.endsWith('/finish')) return Promise.resolve(response(timelineSession('completed')))
      if (url.startsWith('/timeline/sessions?')) {
        return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      }
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await startDailyCamera(wrapper)
    await vi.advanceTimersByTimeAsync(6000)
    await settleTimeline()
    expect(calls.map(([url]) => url)).toContain('/timeline/daily/camera/segment')

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()

    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.some(([url]) => url.endsWith('/finish'))).toBe(false)
    expect(wrapper.element.querySelector('.daily-activity-page')).not.toBeNull()
    expect(wrapper.element.querySelector('.timeline-history-page')).toBeNull()

    segmentResolvers.splice(0).forEach((resolve) => resolve(response(timelineSession('stopping'))))
    await settleTimeline()

    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(wrapper.element.querySelector('.daily-activity-page')).toBeNull()
    expect(wrapper.element.querySelector('.timeline-history-page')).not.toBeNull()
    wrapper.unmount()
    localStorage.clear()
  })

  it('全天时间线导航收尾失败时停留原页并保持 stopping 锁，重试 finish 后离开', async () => {
    vi.useFakeTimers()
    mockTimelineCamera()
    const calls = []
    let finishAttempts = 0
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/behaviors')) return Promise.resolve(response(dailyBehaviors()))
      if (url === '/timeline/sessions') return Promise.resolve(response(timelineSession(), true, 201))
      if (url === '/timeline/daily/camera/segment') return Promise.resolve(response(timelineSession('stopping')))
      if (url.endsWith('/stop') || url.endsWith('/skipped')) {
        return Promise.resolve(response(timelineSession('stopping')))
      }
      if (url.endsWith('/finish')) {
        finishAttempts += 1
        return Promise.resolve(finishAttempts === 1
          ? response({ detail: 'finish 失败，请重试' }, false, 500)
          : response(timelineSession('completed')))
      }
      if (url.startsWith('/timeline/sessions?')) {
        return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      }
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await startDailyCamera(wrapper)

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()

    expect(wrapper.element.querySelector('.daily-activity-page')).not.toBeNull()
    expect(wrapper.element.querySelector('.timeline-history-page')).toBeNull()
    expect(wrapper.element.querySelector('.daily-error').textContent).toContain('finish 失败，请重试')
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()

    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(2)
    expect(wrapper.element.querySelector('.timeline-history-page')).not.toBeNull()
    wrapper.unmount()
    localStorage.clear()
  })

  it('家庭 RTSP 会话导航到历史再返回不会停止且会自动重新挂载', async () => {
    const live = {
      ...timelineSession(), id: 'rtsp-family-live', source: 'rtsp_camera', rtsp_status: 'running',
    }
    let started = false
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/behaviors')) return Promise.resolve(response([timelineBehavior]))
      if (url === '/timeline/rtsp/source') return Promise.resolve(response({ configured: true, url: 'rtsp://cam/live' }))
      if (url === '/timeline/sessions/rtsp' && options.method === 'POST') {
        started = true
        return Promise.resolve(response(live, true, 201))
      }
      if (url.startsWith('/timeline/sessions?') && url.includes('source=rtsp_camera')) {
        return Promise.resolve(response({ items: started ? [live] : [], total: started ? 1 : 0, page: 1, page_size: 20 }))
      }
      if (url.startsWith('/timeline/sessions?')) return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      if (url.endsWith('/stop')) return Promise.resolve(response({ ...live, status: 'completed', rtsp_status: null }))
      if (url === '/timeline/sessions/rtsp-family-live') return Promise.resolve(response(live))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await settleTimeline()
    navigationButton(wrapper, '家庭时间线').click()
    await settleTimeline()
    ;[...wrapper.element.querySelectorAll('.source-switch button')]
      .find((button) => button.textContent.trim() === 'RTSP 摄像头').click()
    await settleTimeline()
    ;[...wrapper.element.querySelectorAll('button')]
      .find((button) => button.textContent.trim() === '开始时间线检测').click()
    await settleTimeline()
    expect(wrapper.element.querySelector('.timeline-session-state').textContent).toBe('运行中')

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()
    expect(wrapper.element.querySelector('.timeline-history-page')).not.toBeNull()
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(0)

    navigationButton(wrapper, '家庭时间线').click()
    await settleTimeline()
    expect(wrapper.element.querySelector('.timeline-session-meta code').textContent).toBe('rtsp-family-live')
    expect(wrapper.element.querySelector('.timeline-session-state').textContent).toBe('运行中')
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(0)
    wrapper.unmount()
  })

  it('全天 RTSP 会话普通导航不停止，返回后重新挂载同一会话', async () => {
    localStorage.clear()
    const live = {
      id: 'rtsp-daily-live', session_id: 'rtsp-daily-live', status: 'running',
      source: 'daily_rtsp_camera', rtsp_status: 'running', activities: [],
      pending_candidates: [], unknown_intervals: [], evidence: [],
      next_window: { segment_seconds: 15, fps: 1 }, timezone: 'Asia/Shanghai',
    }
    let started = false
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url === '/health') return Promise.resolve(response({ status: 'ok' }))
      if (url.startsWith('/behaviors')) return Promise.resolve(response(dailyBehaviors()))
      if (url === '/timeline/rtsp/source') return Promise.resolve(response({ configured: true, url: 'rtsp://cam/live' }))
      if (url === '/timeline/daily/rtsp' && options.method === 'POST') {
        started = true
        return Promise.resolve(response(live, true, 201))
      }
      if (url.startsWith('/timeline/sessions?') && url.includes('source=daily_rtsp_camera')) {
        return Promise.resolve(response({ items: started ? [live] : [], total: started ? 1 : 0, page: 1, page_size: 20 }))
      }
      if (url.startsWith('/timeline/sessions?')) return Promise.resolve(response({ items: [], total: 0, page: 1, page_size: 20 }))
      if (url === '/timeline/preferences') return Promise.resolve(response({ retention_days: 30, evidence_limit_gib: 2 }))
      if (url === '/timeline/daily/sessions/rtsp-daily-live') return Promise.resolve(response(live))
      if (url.endsWith('/stop')) return Promise.resolve(response({ ...live, status: 'completed', rtsp_status: null }))
      return Promise.resolve(response({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await settleTimeline()
    navigationButton(wrapper, '全天时间线').click()
    await settleTimeline()
    ;[...wrapper.element.querySelectorAll('.daily-mode-switch button')]
      .find((button) => button.textContent.trim() === 'RTSP 摄像头').click()
    await settleTimeline()
    ;[...wrapper.element.querySelectorAll('.daily-rtsp-controls button')]
      .find((button) => button.textContent.trim() === '开始检测').click()
    await settleTimeline()
    expect(wrapper.element.querySelector('.daily-rtsp-status').textContent).toBe('运行中')

    navigationButton(wrapper, '历史时间线').click()
    await settleTimeline()
    expect(wrapper.element.querySelector('.timeline-history-page')).not.toBeNull()
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(0)

    navigationButton(wrapper, '全天时间线').click()
    await settleTimeline()
    expect(wrapper.element.querySelector('.daily-rtsp-status').textContent).toBe('运行中')
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(0)
    wrapper.unmount()
    localStorage.clear()
  })

  it('展示 FastAPI 返回的错误详情', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ status: 'ok' }))
      .mockResolvedValueOnce(response({ detail: '请先设置环境变量 DASHSCOPE_API_KEY' }, false, 503))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()

    await chooseVideo(wrapper)
    await submit(wrapper)

    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('DASHSCOPE_API_KEY')
    expect(wrapper.element.textContent).not.toContain('检出 1 个相关片段')
    wrapper.unmount()
  })
})
