import { defineComponent, h, nextTick, provide } from 'vue'
import TimelineDetectionPage from '../src/components/TimelineDetectionPage.vue'
import { flushPromises, mount } from './testUtils'

const behavior = {
  id: 'behavior-1', name: '写作业', kind: 'continuous', version: 1,
  evidence_prompt: '正在书写', exclusions: '', enabled: true,
  default_selected: true, include_daily_summary: true,
  merge_gap_seconds: 30, pair_window_seconds: 60, group_gap_seconds: 120,
  validation_status: 'unverified',
}

function response(payload, ok = true, status = 200) {
  return { ok, status, json: async () => payload }
}

function session(id = 'session-1', status = 'running') {
  return {
    id, status, behaviors: [behavior], observations: [], events: [], evidence: [],
    unknown_intervals: [], evidence_errors: {}, started_at: '2026-12-05T00:00:00+00:00',
    timezone: 'America/New_York',
  }
}

function enableVideo(wrapper) {
  const video = wrapper.element.querySelector('video')
  Object.defineProperties(video, {
    readyState: { value: 2, configurable: true },
    videoWidth: { value: 1280, configurable: true },
    videoHeight: { value: 720, configurable: true },
  })
}

async function setParameter(wrapper, id, value) {
  const input = wrapper.element.querySelector(`#${id}`)
  expect(input, `缺少分析参数输入框 #${id}`).not.toBeNull()
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
}

function parameterFieldset(wrapper) {
  return wrapper.element.querySelector('.timeline-analysis-parameters')
}

async function settle() {
  for (let index = 0; index < 5; index += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

describe('TimelineDetectionPage', () => {
  let track
  let stream
  let getUserMedia

  beforeEach(() => {
    vi.useFakeTimers()
    track = { stop: vi.fn(), addEventListener: vi.fn() }
    stream = { getTracks: () => [track], getVideoTracks: () => [track] }
    getUserMedia = vi.fn().mockResolvedValue(stream)
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } })
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() })
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((callback) => {
      callback(new Blob(['jpeg'], { type: 'image/jpeg' }))
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('仅在主动启动后申请无音频权限，上传有限且严格递增的真实帧时间', async () => {
    const fetchMock = vi.fn().mockImplementation(async (url, options = {}) => {
      if (url.startsWith('/behaviors')) return response([behavior])
      if (url === '/timeline/sessions' && options.method === 'POST') return response(session(), true, 201)
      if (url.endsWith('/segments')) return response(session())
      return response(session())
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage, { segment: 1, fps: 1, workers: 1 })
    await settle()
    enableVideo(wrapper)

    expect(getUserMedia).not.toHaveBeenCalled()
    expect(wrapper.element.querySelector('.timeline-page-intro h1')?.textContent).toBe('家庭行为时间线')
    expect(wrapper.element.querySelector('.timeline-behavior-option.is-selected .behavior-option-copy')).not.toBeNull()
    expect(wrapper.element.querySelector('.timeline-session-state')).not.toBeNull()
    for (const metric of ['captured', 'pending', 'skipped', 'completed']) {
      expect(wrapper.element.querySelector(`.timeline-metric[data-metric="${metric}"]`)).not.toBeNull()
    }
    const startButton = [...wrapper.element.querySelectorAll('button')].find((button) => button.textContent.trim() === '开始时间线检测')
    expect(startButton.classList.contains('ui-button', 'ui-button-primary')).toBe(true)
    await wrapper.vm.start()
    await settle()
    const stopButton = [...wrapper.element.querySelectorAll('button')].find((button) => button.textContent.trim() === '停止并完成会话')
    expect(stopButton.classList.contains('ui-button', 'ui-button-danger')).toBe(true)
    expect(getUserMedia).toHaveBeenCalledWith({ video: true, audio: false })
    const createBody = JSON.parse(fetchMock.mock.calls.find(([url]) => url === '/timeline/sessions')[1].body)
    expect(createBody.behavior_ids).toEqual(['behavior-1'])
    expect(wrapper.element.querySelector('.timeline-view').textContent).toContain('2026-12-04 19:00:00')

    await vi.advanceTimersByTimeAsync(1000)
    await settle()
    const segmentCall = fetchMock.mock.calls.find(([url]) => url.endsWith('/segments'))
    const offsets = JSON.parse(segmentCall[1].body.get('frame_offsets'))
    expect(offsets.length).toBeGreaterThan(0)
    expect(offsets.every(Number.isFinite)).toBe(true)
    expect(offsets.every((value, index) => index === 0 || value > offsets[index - 1])).toBe(true)
    expect(segmentCall[1].body.getAll('frames').length).toBe(offsets.length)
    await wrapper.vm.stop()
    await settle()
    wrapper.unmount()
  })

  it('并发饱和时记录 skipped，不继续排队', async () => {
    const segmentResolvers = []
    const skipped = vi.fn()
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(session(), true, 201))
      if (url.endsWith('/segments')) return new Promise((resolve) => { segmentResolvers.push(resolve) })
      if (url.endsWith('/skipped')) {
        skipped(JSON.parse(options.body))
        return Promise.resolve(response(session()))
      }
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage, { segment: 1, fps: 1, workers: 1 })
    await settle()
    enableVideo(wrapper)
    await wrapper.vm.start()
    await vi.advanceTimersByTimeAsync(2000)
    await settle()

    expect(skipped).toHaveBeenCalled()
    expect(skipped.mock.calls[0][0]).toMatchObject({ start: 1, end: 2, reason_type: 'queue_full' })
    expect(wrapper.element.textContent).toContain('已跳过 1')
    segmentResolvers.splice(0).forEach((resolve) => resolve(response(session())))
    await wrapper.vm.stop()
    await settle()
    wrapper.unmount()
  })

  it('每十秒心跳，停止立即关闭轨道并等待在途请求后 finish', async () => {
    const segmentResolvers = []
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(session(), true, 201))
      if (url.endsWith('/segments')) return new Promise((resolve) => { segmentResolvers.push(resolve) })
      if (url.endsWith('/stop')) return Promise.resolve(response(session('session-1', 'stopping')))
      return Promise.resolve(response(session('session-1', 'completed')))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage, { segment: 1, fps: 1, workers: 1 })
    await settle()
    enableVideo(wrapper)
    await wrapper.vm.start()
    await vi.advanceTimersByTimeAsync(1000)
    await vi.advanceTimersByTimeAsync(10000)
    expect(calls.filter(([url]) => url.endsWith('/heartbeat'))).toHaveLength(1)

    const stopping = wrapper.vm.stop()
    expect(track.stop).toHaveBeenCalledOnce()
    expect(calls.some(([url]) => url.endsWith('/stop'))).toBe(true)
    expect(calls.some(([url]) => url.endsWith('/finish'))).toBe(false)
    segmentResolvers.splice(0).forEach((resolve) => resolve(response(session('session-1', 'stopping'))))
    await stopping
    await settle()
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    wrapper.unmount()
  })

  it('无在途窗口时，stop 到 finish 期间保持收尾状态并阻止重新开始', async () => {
    let resolveStop
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(session(), true, 201))
      if (url.endsWith('/stop')) return new Promise((resolve) => { resolveStop = resolve })
      if (url.endsWith('/finish')) return Promise.resolve(response(session('session-1', 'completed')))
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage, { segment: 30, fps: 1, workers: 1 })
    await settle()
    await wrapper.vm.start()
    await settle()

    const stopping = wrapper.vm.stop()
    await settle()
    expect(wrapper.element.textContent).toContain('正在完成会话收尾')
    const startButton = [...wrapper.element.querySelectorAll('button')].find((button) => button.textContent.trim() === '开始时间线检测')
    expect(startButton.disabled).toBe(true)
    expect(wrapper.element.querySelector('.timeline-behavior-picker').disabled).toBe(true)
    await wrapper.vm.start()
    await settle()
    expect(getUserMedia).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls.filter(([url]) => url === '/timeline/sessions')).toHaveLength(1)
    expect(fetchMock.mock.calls.some(([url]) => url.endsWith('/finish'))).toBe(false)

    resolveStop(response(session('session-1', 'stopping')))
    expect(await stopping).toBe(true)
    await settle()
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(wrapper.element.textContent).toContain('本次会话已完成')
    wrapper.unmount()
  })

  it('正常运行 stop 响应丢失时仍 finish，重入停止不会重复请求', async () => {
    let resolveFinish
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(session(), true, 201))
      if (url.endsWith('/stop')) return Promise.reject(new TypeError('stop 响应丢失'))
      if (url.endsWith('/finish')) return new Promise((resolve) => { resolveFinish = resolve })
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage, { segment: 30, fps: 1, workers: 1 })
    await settle()
    await wrapper.vm.start()
    await settle()

    const stopping = wrapper.vm.stop()
    await settle()
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    const retry = wrapper.vm.stop()
    await settle()
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)

    resolveFinish(response(session('session-1', 'completed')))
    expect(await stopping).toBe(true)
    expect(await retry).toBe(true)
    await settle()
    expect(wrapper.element.textContent).toContain('本次会话已完成')
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    wrapper.unmount()
  })

  it('正常运行 stop 未提交且 finish 冲突时收尾失败并保持锁定', async () => {
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(session(), true, 201))
      if (url.endsWith('/stop')) return Promise.reject(new TypeError('stop 未提交'))
      if (url.endsWith('/finish')) {
        return Promise.resolve(response({ detail: '只有停止中的会话可以完成' }, false, 409))
      }
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage, { segment: 30, fps: 1, workers: 1 })
    await settle()
    await wrapper.vm.start()
    await settle()

    expect(await wrapper.vm.stop()).toBe(false)
    await settle()
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('只有停止中的会话可以完成')
    expect(wrapper.element.querySelector('.timeline-behavior-picker').disabled).toBe(true)
    wrapper.unmount()
  })

  it('在途窗口完成后，finish 尚未完成时仍禁止重新开始', async () => {
    const segmentResolvers = []
    let resolveFinish
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(session(), true, 201))
      if (url.endsWith('/segments')) return new Promise((resolve) => { segmentResolvers.push(resolve) })
      if (url.endsWith('/stop')) return Promise.resolve(response(session('session-1', 'stopping')))
      if (url.endsWith('/finish')) return new Promise((resolve) => { resolveFinish = resolve })
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage, { segment: 1, fps: 1, workers: 1 })
    await settle()
    enableVideo(wrapper)
    await wrapper.vm.start()
    await vi.advanceTimersByTimeAsync(1000)
    await settle()

    const stopping = wrapper.vm.stop()
    await settle()
    segmentResolvers.splice(0).forEach((resolve) => resolve(response(session('session-1', 'stopping'))))
    await settle()
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(wrapper.element.textContent).toContain('正在完成会话收尾')
    const startButton = [...wrapper.element.querySelectorAll('button')].find((button) => button.textContent.trim() === '开始时间线检测')
    expect(startButton.disabled).toBe(true)
    await wrapper.vm.start()
    await settle()
    expect(getUserMedia).toHaveBeenCalledTimes(1)

    resolveFinish(response(session('session-1', 'completed')))
    await stopping
    await settle()
    expect(wrapper.element.textContent).toContain('本次会话已完成')
    wrapper.unmount()
  })

  it('延迟创建在停止后到达时仍以零偏移 stop 和 finish，并释放媒体轨道', async () => {
    let resolveCreate
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return new Promise((resolve) => { resolveCreate = resolve })
      if (url.endsWith('/stop')) return Promise.resolve(response(session('session-1', 'stopping')))
      if (url.endsWith('/finish')) return Promise.resolve(response(session('session-1', 'completed')))
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage)
    await settle()
    const starting = wrapper.vm.start()
    await settle()
    expect(resolveCreate).toBeTypeOf('function')

    const stopping = wrapper.vm.stop()
    await settle()
    expect(track.stop).toHaveBeenCalledOnce()
    expect(calls.some(([url]) => url.endsWith('/finish'))).toBe(false)

    resolveCreate(response(session(), true, 201))
    await Promise.all([starting, stopping])
    await settle()

    const stopCall = calls.find(([url]) => url.endsWith('/stop'))
    expect(stopCall).toBeTruthy()
    expect(JSON.parse(stopCall[1].body)).toEqual({ end_offset: 0, last_allocated_end: 0 })
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(wrapper.element.textContent).toContain('本次会话已完成')
    await vi.advanceTimersByTimeAsync(10000)
    expect(calls.some(([url]) => url.endsWith('/heartbeat'))).toBe(false)
    wrapper.unmount()
  })

  it('延迟收尾失败时展示错误、保持收尾锁并清除心跳', async () => {
    let resolveCreate
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return new Promise((resolve) => { resolveCreate = resolve })
      if (url.endsWith('/stop')) {
        return Promise.resolve(response({ detail: '延迟 stop 失败' }, false, 500))
      }
      if (url.endsWith('/finish')) {
        return Promise.resolve(response({ detail: '延迟 finish 失败' }, false, 500))
      }
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage)
    await settle()
    const starting = wrapper.vm.start()
    await settle()
    const stopping = wrapper.vm.stop()
    resolveCreate(response(session(), true, 201))

    await Promise.all([starting, stopping])
    await settle()

    expect(await stopping).toBe(false)
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('延迟 finish 失败')
    expect(wrapper.element.querySelector('.timeline-behavior-picker').disabled).toBe(true)
    const startButton = [...wrapper.element.querySelectorAll('button')]
      .find((button) => button.textContent.trim() === '开始时间线检测')
    expect(startButton.disabled).toBe(true)
    await vi.advanceTimersByTimeAsync(10000)
    expect(calls.some(([url]) => url.endsWith('/heartbeat'))).toBe(false)
    wrapper.unmount()
  })

  it('延迟创建收尾未决时禁止重新开始或修改行为', async () => {
    const createResolvers = []
    let resolveStop
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') {
        return new Promise((resolve) => { createResolvers.push(resolve) })
      }
      if (url.endsWith('/stop')) return new Promise((resolve) => { resolveStop = resolve })
      if (url.endsWith('/finish')) return Promise.resolve(response(session('session-1', 'completed')))
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage)
    await settle()
    const starting = wrapper.vm.start()
    await settle()
    const stopping = wrapper.vm.stop()
    createResolvers[0](response(session(), true, 201))
    await settle()
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)

    const restarting = wrapper.vm.start()
    await settle()
    const restartCount = getUserMedia.mock.calls.length
    const startButton = [...wrapper.element.querySelectorAll('button')]
      .find((button) => button.textContent.trim() === '开始时间线检测')
    const startDisabled = startButton.disabled
    const behaviorsDisabled = wrapper.element.querySelector('.timeline-behavior-picker').disabled

    resolveStop(response(session('session-1', 'stopping')))
    createResolvers.slice(1).forEach((resolve) => resolve(response(session('session-2'), true, 201)))
    await Promise.all([starting, stopping, restarting])
    await settle()
    wrapper.unmount()

    expect(restartCount).toBe(1)
    expect(startDisabled).toBe(true)
    expect(behaviorsDisabled).toBe(true)
    expect(calls.filter(([url]) => url === '/timeline/sessions')).toHaveLength(1)
  })

  it('延迟 stop 失败但 finish 已完成时返回成功、解锁并允许重新开始', async () => {
    let resolveCreate
    const calls = []
    let createCount = 0
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') {
        createCount += 1
        if (createCount === 1) return new Promise((resolve) => { resolveCreate = resolve })
        return Promise.resolve(response(session('session-2'), true, 201))
      }
      if (url.endsWith('/stop')) {
        return Promise.resolve(response({ detail: 'stop 响应丢失' }, false, 500))
      }
      if (url.endsWith('/finish')) return Promise.resolve(response(session('session-1', 'completed')))
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage)
    await settle()
    const starting = wrapper.vm.start()
    await settle()
    const stopping = wrapper.vm.stop()
    resolveCreate(response(session(), true, 201))
    await Promise.all([starting, stopping])
    await settle()

    expect(await stopping).toBe(true)
    expect(wrapper.element.textContent).toContain('本次会话已完成')
    expect(wrapper.element.querySelector('[role="alert"]')).toBeNull()
    expect(wrapper.element.querySelector('.timeline-behavior-picker').disabled).toBe(false)
    const startButton = [...wrapper.element.querySelectorAll('button')]
      .find((button) => button.textContent.trim() === '开始时间线检测')
    expect(startButton.disabled).toBe(false)

    await wrapper.vm.start()
    await settle()
    expect(getUserMedia).toHaveBeenCalledTimes(2)
    expect(calls.filter(([url]) => url === '/timeline/sessions')).toHaveLength(2)
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    wrapper.unmount()
  })

  it('延迟创建进入受管 stop 后卸载，仍仅 finish 一次且不更新已卸载页面', async () => {
    let resolveCreate
    let resolveStop
    const calls = []
    const sessionSpy = vi.fn()
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return new Promise((resolve) => { resolveCreate = resolve })
      if (url.endsWith('/stop')) return new Promise((resolve) => { resolveStop = resolve })
      if (url.endsWith('/finish')) return Promise.resolve(response(session('session-1', 'completed')))
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage, { onSessionChange: sessionSpy })
    await settle()
    const starting = wrapper.vm.start()
    await settle()
    const stopping = wrapper.vm.stop()
    resolveCreate(response(session(), true, 201))
    await settle()
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)

    wrapper.unmount()
    const emissionsAtUnmount = sessionSpy.mock.calls.length
    resolveStop(response(session('session-1', 'stopping')))
    await Promise.all([starting, stopping])
    await settle()

    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(sessionSpy).toHaveBeenCalledTimes(emissionsAtUnmount)
    expect(track.stop).toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(10000)
    expect(calls.some(([url]) => url.endsWith('/heartbeat'))).toBe(false)
  })

  it('延迟创建在卸载后到达时仍完成零偏移收尾，不留下 running 会话', async () => {
    let resolveCreate
    const calls = []
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      calls.push([url, options])
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return new Promise((resolve) => { resolveCreate = resolve })
      if (url.endsWith('/stop')) return Promise.resolve(response(session('session-1', 'stopping')))
      if (url.endsWith('/finish')) return Promise.resolve(response(session('session-1', 'completed')))
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage)
    await settle()
    const starting = wrapper.vm.start()
    await settle()
    expect(resolveCreate).toBeTypeOf('function')

    wrapper.unmount()
    expect(track.stop).toHaveBeenCalledOnce()
    resolveCreate(response(session(), true, 201))
    await starting
    await settle()

    const stopCall = calls.find(([url]) => url.endsWith('/stop'))
    expect(stopCall).toBeTruthy()
    expect(JSON.parse(stopCall[1].body)).toEqual({ end_offset: 0, last_allocated_end: 0 })
    expect(calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(10000)
    expect(calls.some(([url]) => url.endsWith('/heartbeat'))).toBe(false)
  })

  it('创建会话失败关闭轨道，卸载中止请求；截图存储告警可见', async () => {
    getUserMedia.mockRejectedValueOnce(new DOMException('denied', 'NotAllowedError'))
    const fetchMock = vi.fn().mockResolvedValue(response([behavior]))
    vi.stubGlobal('fetch', fetchMock)
    const denied = mount(TimelineDetectionPage)
    await settle()
    await denied.vm.start()
    expect(denied.element.textContent).toContain('摄像头权限被拒绝')
    expect(fetchMock.mock.calls.some(([url]) => url === '/timeline/sessions')).toBe(false)
    denied.unmount()

    getUserMedia.mockResolvedValueOnce(stream)
    fetchMock.mockImplementation((url, options = {}) => {
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response({ detail: '缺少密钥' }, false, 503))
      return Promise.resolve(response(session()))
    })
    const failed = mount(TimelineDetectionPage)
    await settle()
    await failed.vm.start()
    expect(track.stop).toHaveBeenCalled()
    expect(failed.element.textContent).toContain('缺少密钥')
    failed.unmount()

    const warningSession = session()
    warningSession.observations = [{ window_id: 'w0', evidence_errors: { 'behavior-1': '截图配额已满' } }]
    fetchMock.mockImplementation((url, options = {}) => {
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(session(), true, 201))
      if (url.endsWith('/segments')) return Promise.resolve(response(warningSession))
      return Promise.resolve(response(session()))
    })
    const warning = mount(TimelineDetectionPage, { segment: 1, fps: 1, workers: 1 })
    await settle()
    enableVideo(warning)
    await warning.vm.start()
    await vi.advanceTimersByTimeAsync(1000)
    await settle()
    expect(warning.element.textContent).toContain('截图配额已满')
    const segmentCall = fetchMock.mock.calls.find(([url]) => url.endsWith('/segments'))
    const signal = segmentCall[1].signal
    warning.unmount()
    expect(signal.aborted).toBe(true)
    expect(track.stop).toHaveBeenCalled()
  })

  it('分析参数默认 15/1/1，编辑后同时用于会话和实际采集窗口', async () => {
    const fetchMock = vi.fn().mockImplementation(async (url, options = {}) => {
      if (url.startsWith('/behaviors')) return response([behavior])
      if (url === '/timeline/sessions' && options.method === 'POST') return response(session(), true, 201)
      return response(session())
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage)
    await settle()
    enableVideo(wrapper)

    expect(wrapper.element.querySelector('#timeline-segment')?.value).toBe('15')
    expect(wrapper.element.querySelector('#timeline-fps')?.value).toBe('1')
    expect(wrapper.element.querySelector('#timeline-workers')?.value).toBe('1')
    expect(wrapper.element.textContent).toContain('全部行为共用')
    await setParameter(wrapper, 'timeline-segment', '7.5')
    await setParameter(wrapper, 'timeline-fps', '2')
    await setParameter(wrapper, 'timeline-workers', '3')
    await wrapper.vm.start()
    await settle()

    const createCall = fetchMock.mock.calls.find(([url]) => url === '/timeline/sessions')
    expect(JSON.parse(createCall[1].body)).toMatchObject({ segment: 7.5, fps: 2, workers: 3 })
    await vi.advanceTimersByTimeAsync(7500)
    await settle()
    const segmentCall = fetchMock.mock.calls.find(([url]) => url.endsWith('/segments'))
    expect(segmentCall[1].body.get('start')).toBe('0')
    expect(segmentCall[1].body.get('end')).toBe('7.5')
    expect(JSON.parse(segmentCall[1].body.get('frame_offsets'))).toHaveLength(15)

    await wrapper.vm.stop()
    await settle()
    wrapper.unmount()
  })

  it.each([
    ['timeline-segment', '0', '分段时长必须是大于 0 的有限数值'],
    ['timeline-segment', '', '分段时长必须是大于 0 的有限数值'],
    ['timeline-segment', '0.000001', '分段时长不能小于 0.1 秒'],
    ['timeline-fps', '-1', '抽帧频率必须是大于 0 的有限数值'],
    ['timeline-workers', '0', '并发数必须是大于等于 1 的整数'],
    ['timeline-workers', '1.5', '并发数必须是大于等于 1 的整数'],
    ['timeline-workers', '33', '并发数不能超过 32'],
  ])('非法分析参数 %s=%s 在申请摄像头权限前阻止开始', async (id, value, message) => {
    const fetchMock = vi.fn().mockResolvedValue(response([behavior]))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage)
    await settle()

    await setParameter(wrapper, id, value)
    await wrapper.vm.start()
    await settle()

    expect(wrapper.element.querySelector('[role="alert"]')?.textContent).toContain(message)
    expect(getUserMedia).not.toHaveBeenCalled()
    expect(fetchMock.mock.calls.some(([url]) => url === '/timeline/sessions')).toBe(false)
    wrapper.unmount()
  })

  it('分析参数组合使单个窗口超过 256 帧时阻止开始', async () => {
    const fetchMock = vi.fn().mockResolvedValue(response([behavior]))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage)
    await settle()

    await setParameter(wrapper, 'timeline-segment', '300')
    await setParameter(wrapper, 'timeline-fps', '1')
    await wrapper.vm.start()
    await settle()

    expect(wrapper.element.querySelector('[role="alert"]')?.textContent).toContain('分段时长 × 抽帧 FPS 不能超过 256 帧')
    expect(getUserMedia).not.toHaveBeenCalled()
    expect(fetchMock.mock.calls.some(([url]) => url === '/timeline/sessions')).toBe(false)
    wrapper.unmount()
  })

  it('分析参数在运行、stop 未决、finish 未决和收尾失败时保持锁定', async () => {
    let resolveStop
    let resolveFinish
    let finishAttempts = 0
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') return Promise.resolve(response(session(), true, 201))
      if (url.endsWith('/stop')) return new Promise((resolve) => { resolveStop = resolve })
      if (url.endsWith('/finish')) {
        finishAttempts += 1
        if (finishAttempts === 1) return new Promise((resolve) => { resolveFinish = resolve })
        return Promise.resolve(response({ detail: 'finish 冲突' }, false, 409))
      }
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage, { segment: 30, fps: 1, workers: 1 })
    await settle()
    expect(parameterFieldset(wrapper)?.disabled).toBe(false)

    await wrapper.vm.start()
    await settle()
    expect(parameterFieldset(wrapper)?.disabled).toBe(true)
    const stopping = wrapper.vm.stop()
    await settle()
    expect(parameterFieldset(wrapper)?.disabled).toBe(true)

    resolveStop(response(session('session-1', 'stopping')))
    await settle()
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/finish'))).toHaveLength(1)
    expect(parameterFieldset(wrapper)?.disabled).toBe(true)

    resolveFinish(response({ detail: 'finish 冲突' }, false, 409))
    expect(await stopping).toBe(false)
    await settle()
    expect(parameterFieldset(wrapper)?.disabled).toBe(true)
    wrapper.unmount()
  })

  it('分析参数修改只影响完成后的下一次会话', async () => {
    const createBodies = []
    let createCount = 0
    const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
      if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
      if (url === '/timeline/sessions') {
        createBodies.push(JSON.parse(options.body))
        createCount += 1
        return Promise.resolve(response(session(`session-${createCount}`), true, 201))
      }
      if (url.endsWith('/stop')) return Promise.resolve(response(session(`session-${createCount}`, 'stopping')))
      if (url.endsWith('/finish')) return Promise.resolve(response(session(`session-${createCount}`, 'completed')))
      return Promise.resolve(response(session()))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(TimelineDetectionPage)
    await settle()

    await setParameter(wrapper, 'timeline-segment', '20')
    await wrapper.vm.start()
    await settle()
    expect(await wrapper.vm.stop()).toBe(true)
    await settle()
    expect(parameterFieldset(wrapper)?.disabled).toBe(false)

    await setParameter(wrapper, 'timeline-segment', '25')
    await setParameter(wrapper, 'timeline-fps', '2')
    await setParameter(wrapper, 'timeline-workers', '2')
    await wrapper.vm.start()
    await settle()

    expect(createBodies).toHaveLength(2)
    expect(createBodies[0]).toMatchObject({ segment: 20, fps: 1, workers: 1 })
    expect(createBodies[1]).toMatchObject({ segment: 25, fps: 2, workers: 2 })
    await wrapper.vm.stop()
    await settle()
    wrapper.unmount()
  })
})

// ---------- RTSP 摄像头（Task 8） ----------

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

function rtspEvent(eventId = 'evt-1', behaviorId = 'behavior-1') {
  return {
    event_id: eventId, record_type: 'event', behavior_id: behaviorId,
    start_offset: 0, end_offset: 10,
    start_at: '2026-12-05T00:00:05+00:00', end_at: '2026-12-05T00:00:15+00:00',
    coverage_seconds: 10, effective_seconds: 10, has_unknown_gap: false,
    confidence_summary: [], source_window_ids: [],
  }
}

function rtspSession(id = 'session-rtsp-1', status = 'running', overrides = {}) {
  return {
    id, status, source: 'rtsp_camera',
    behaviors: [behavior], observations: [], events: [], evidence: [],
    unknown_intervals: [], evidence_errors: {},
    started_at: '2026-12-05T00:00:00+00:00', ended_at: null,
    timezone: 'America/New_York',
    rtsp_status: status === 'running' ? 'running' : (status === 'stopping' ? 'stopping' : null),
    ...overrides,
  }
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

function mockRtspFetch(handlers = {}) {
  const calls = []
  const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
    calls.push([url, options])
    if (url.startsWith('/behaviors')) return Promise.resolve(response([behavior]))
    if (url === '/timeline/rtsp/source') {
      return Promise.resolve(handlers.source ? handlers.source() : response(sourceSummary()))
    }
    if (url.startsWith('/timeline/sessions?')) {
      return Promise.resolve(handlers.list
        ? handlers.list()
        : response({ total: 0, page: 1, page_size: 20, items: [] }))
    }
    if (url === '/timeline/sessions/rtsp' && options.method === 'POST') {
      return Promise.resolve(handlers.start
        ? handlers.start(JSON.parse(options.body))
        : response(rtspSession(), true, 201))
    }
    if (url === '/timeline/sessions' && options.method === 'POST') {
      return Promise.resolve(handlers.create
        ? handlers.create(JSON.parse(options.body))
        : response(session('session-camera-1', 'running'), true, 201))
    }
    if (url.endsWith('/finish') && options.method === 'POST') {
      return Promise.resolve(handlers.finish
        ? handlers.finish(url.split('/')[3])
        : response(session(url.split('/')[3], 'completed')))
    }
    const stopMatch = url.match(/^\/timeline\/sessions\/([^/]+)\/stop$/)
    if (stopMatch && options.method === 'POST') {
      return Promise.resolve(handlers.stop
        ? handlers.stop(stopMatch[1], JSON.parse(options.body))
        : response(rtspSession(stopMatch[1], 'completed')))
    }
    const getMatch = url.match(/^\/timeline\/sessions\/([^/]+)$/)
    if (getMatch) {
      return Promise.resolve(handlers.get ? handlers.get(getMatch[1]) : response(rtspSession(getMatch[1])))
    }
    return Promise.resolve(response({ detail: `测试未处理的请求：${url}` }, false, 500))
  })
  vi.stubGlobal('fetch', fetchMock)
  return { calls, fetchMock }
}

function mountRtspPage(props = {}, listeners = {}) {
  const setModalOpen = vi.fn()
  const Harness = defineComponent({
    setup() {
      provide('setModalOpen', setModalOpen)
      return () => h(TimelineDetectionPage, { ...props, ...listeners })
    },
  })
  const wrapper = mount(Harness)
  return { wrapper, setModalOpen }
}

function clickButton(root, text) {
  const button = Array.from(root.querySelectorAll('button'))
    .find((item) => item.textContent.trim() === text)
  expect(button, `找不到按钮：${text}`).toBeTruthy()
  expect(button.disabled, `按钮不可用：${text}`).toBe(false)
  button.click()
  return button
}

function findButton(root, text) {
  return Array.from(root.querySelectorAll('button'))
    .find((item) => item.textContent.trim() === text)
}

async function flush() {
  await settle()
  await vi.advanceTimersByTimeAsync(0)
  await settle()
}

describe('TimelineDetectionPage · RTSP 摄像头', () => {
  let getUserMedia

  beforeEach(() => {
    vi.useFakeTimers()
    getUserMedia = vi.fn().mockResolvedValue({
      getTracks: () => [], getVideoTracks: () => [],
    })
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } })
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('来源切换渲染 RTSP 脱敏源摘要，配置弹窗经 setModalOpen 圈定背景', async () => {
    mockRtspFetch()
    const { wrapper, setModalOpen } = mountRtspPage()
    await flush()

    // 默认浏览器摄像头：不出现 RTSP 控件
    expect(wrapper.element.textContent).toContain('仅在点击开始后调用摄像头')
    expect(wrapper.element.textContent).not.toContain('RTSP 源')
    expect(findButton(wrapper.element, '配置')).toBeUndefined()

    clickButton(wrapper.element, 'RTSP 摄像头')
    await flush()
    expect(wrapper.element.textContent).not.toContain('仅在点击开始后调用摄像头')
    expect(wrapper.element.querySelector('code')?.textContent).toBe('rtsp://192.168.1.10:554/stream')
    expect(wrapper.element.textContent).toContain('用户名 a***')
    expect(wrapper.element.textContent).toContain('密码已设置')
    expect(wrapper.element.textContent).toContain('客厅摄像头')
    expect(getUserMedia).not.toHaveBeenCalled()

    const configButton = findButton(wrapper.element, '配置')
    configButton.focus()
    configButton.click()
    await flush()
    expect(wrapper.element.querySelector('[role="dialog"]')).not.toBeNull()
    expect(document.activeElement.id).toBe('rtsp-source-url')
    expect(setModalOpen).toHaveBeenLastCalledWith(true)

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flush()
    expect(wrapper.element.querySelector('[role="dialog"]')).toBeNull()
    expect(document.activeElement).toBe(configButton)
    expect(setModalOpen).toHaveBeenLastCalledWith(false)

    clickButton(wrapper.element, '浏览器摄像头')
    await flush()
    expect(wrapper.element.textContent).toContain('仅在点击开始后调用摄像头')
    expect(wrapper.element.textContent).not.toContain('用户名 a***')
    wrapper.unmount()
  })

  it('RTSP 开始沿用表单参数调用 startRtspSession，全程不申请浏览器摄像头', async () => {
    const { calls } = mockRtspFetch()
    const { wrapper } = mountRtspPage({ segment: 15, fps: 1, workers: 1 })
    await flush()
    clickButton(wrapper.element, 'RTSP 摄像头')
    await flush()

    await setParameter(wrapper, 'timeline-segment', '7.5')
    await setParameter(wrapper, 'timeline-fps', '2')
    await setParameter(wrapper, 'timeline-workers', '3')
    clickButton(wrapper.element, '开始时间线检测')
    await flush()

    const startCall = calls.find(([url]) => url === '/timeline/sessions/rtsp')
    expect(startCall).toBeTruthy()
    expect(startCall[1].method).toBe('POST')
    const body = JSON.parse(startCall[1].body)
    expect(body.behavior_ids).toEqual(['behavior-1'])
    expect(body).toMatchObject({ segment: 7.5, fps: 2, workers: 3 })
    expect(typeof body.timezone).toBe('string')
    expect(body.timezone.length).toBeGreaterThan(0)
    expect(getUserMedia).not.toHaveBeenCalled()

    expect(wrapper.element.querySelector('.timeline-session-state').textContent).toBe('运行中')
    expect(findButton(wrapper.element, '停止并完成会话')).toBeTruthy()
    expect(wrapper.element.querySelector('.timeline-behavior-picker').disabled).toBe(true)
    expect(parameterFieldset(wrapper).disabled).toBe(true)
    wrapper.unmount()
  })

  it('RTSP 开始沿用行为与参数校验，非法输入不发起启动请求', async () => {
    const { calls } = mockRtspFetch()
    const { wrapper } = mountRtspPage()
    await flush()
    clickButton(wrapper.element, 'RTSP 摄像头')
    await flush()

    wrapper.element.querySelector('.timeline-behavior-option input').click()
    await nextTick()
    clickButton(wrapper.element, '开始时间线检测')
    await flush()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('请至少选择一个行为。')

    wrapper.element.querySelector('.timeline-behavior-option input').click()
    await nextTick()
    await setParameter(wrapper, 'timeline-workers', '33')
    clickButton(wrapper.element, '开始时间线检测')
    await flush()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('并发数不能超过 32')

    await setParameter(wrapper, 'timeline-workers', '1')
    await setParameter(wrapper, 'timeline-segment', '300')
    clickButton(wrapper.element, '开始时间线检测')
    await flush()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('分段时长 × 抽帧 FPS 不能超过 256 帧')

    expect(calls.some(([url]) => url === '/timeline/sessions/rtsp')).toBe(false)
    expect(getUserMedia).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('运行中轮询 getTimelineSession 渲染新事件，终止状态停止轮询', async () => {
    let polls = 0
    const { calls } = mockRtspFetch({
      get: () => {
        polls += 1
        if (polls === 1) {
          return response(rtspSession('session-rtsp-1', 'running', {
            events: [rtspEvent('evt-1'), rtspEvent('evt-2')],
          }))
        }
        return response(rtspSession('session-rtsp-1', 'completed', {
          rtsp_status: null, events: [rtspEvent('evt-1'), rtspEvent('evt-2')],
        }))
      },
    })
    const { wrapper } = mountRtspPage()
    await flush()
    clickButton(wrapper.element, 'RTSP 摄像头')
    await flush()
    clickButton(wrapper.element, '开始时间线检测')
    await flush()
    expect(wrapper.element.querySelector('[data-review-id="evt-1"]')).toBeNull()

    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(wrapper.element.querySelector('[data-review-id="evt-1"]')).not.toBeNull()
    expect(wrapper.element.querySelector('[data-review-id="evt-2"]')).not.toBeNull()

    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(wrapper.element.querySelector('.timeline-session-state').textContent).toBe('已停止')

    const settled = calls.filter(([url]) => url === '/timeline/sessions/session-rtsp-1').length
    await vi.advanceTimersByTimeAsync(10000)
    await flush()
    expect(calls.filter(([url]) => url === '/timeline/sessions/session-rtsp-1')).toHaveLength(settled)
    wrapper.unmount()
  })

  it('旧会话滞后轮询响应不覆盖新会话，卸载后的响应不再更新页面', async () => {
    const pendingPolls = []
    let startCount = 0
    const sessionSpy = vi.fn()
    mockRtspFetch({
      start: () => {
        startCount += 1
        return response(rtspSession(`session-rtsp-${startCount}`, 'running'), true, 201)
      },
      get: () => {
        const poll = deferred()
        pendingPolls.push(poll)
        return poll.promise
      },
    })
    const { wrapper } = mountRtspPage({}, { onSessionChange: sessionSpy })
    await flush()
    clickButton(wrapper.element, 'RTSP 摄像头')
    await flush()
    clickButton(wrapper.element, '开始时间线检测')
    await flush()
    expect(wrapper.element.querySelector('.timeline-session-meta code').textContent).toBe('session-rtsp-1')

    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(pendingPolls).toHaveLength(1)

    clickButton(wrapper.element, '停止并完成会话')
    await flush()
    clickButton(wrapper.element, '开始时间线检测')
    await flush()
    expect(wrapper.element.querySelector('.timeline-session-meta code').textContent).toBe('session-rtsp-2')

    // 旧会话的滞后响应此刻才到达：不得覆盖新会话
    pendingPolls[0].resolve(response(rtspSession('session-rtsp-1', 'running', {
      events: [rtspEvent('evt-old')],
    })))
    await flush()
    expect(wrapper.element.querySelector('.timeline-session-meta code').textContent).toBe('session-rtsp-2')
    expect(wrapper.element.querySelector('[data-review-id="evt-old"]')).toBeNull()

    // 卸载后的响应不再触发任何 session-change
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(pendingPolls).toHaveLength(2)
    const emissionsAtUnmount = sessionSpy.mock.calls.length
    wrapper.unmount()
    pendingPolls[1].resolve(response(rtspSession('session-rtsp-2', 'running', {
      events: [rtspEvent('evt-late')],
    })))
    await flush()
    expect(sessionSpy).toHaveBeenCalledTimes(emissionsAtUnmount)
  })

  it('停止为单次无偏移 stopTimelineSession 调用，按钮停留“停止中…”直至终态', async () => {
    const stopCall = deferred()
    const { calls } = mockRtspFetch({ stop: () => stopCall.promise })
    const { wrapper } = mountRtspPage()
    await flush()
    clickButton(wrapper.element, 'RTSP 摄像头')
    await flush()
    clickButton(wrapper.element, '开始时间线检测')
    await flush()

    clickButton(wrapper.element, '停止并完成会话')
    await flush()
    const stoppingButton = findButton(wrapper.element, '停止中…')
    expect(stoppingButton).toBeTruthy()
    expect(stoppingButton.disabled).toBe(true)
    expect(findButton(wrapper.element, '停止并完成会话')).toBeUndefined()

    // 停止请求期间轮询已作废，不再发起会话查询
    await vi.advanceTimersByTimeAsync(5000)
    await flush()
    expect(calls.filter(([url]) => url === '/timeline/sessions/session-rtsp-1')).toHaveLength(0)

    const stopCalls = calls.filter(([url]) => url.endsWith('/stop'))
    expect(stopCalls).toHaveLength(1)
    expect(stopCalls[0][0]).toBe('/timeline/sessions/session-rtsp-1/stop')
    expect(JSON.parse(stopCalls[0][1].body)).toEqual({})

    stopCall.resolve(response(rtspSession('session-rtsp-1', 'completed', { rtsp_status: null })))
    await flush()
    expect(wrapper.element.querySelector('.timeline-session-state').textContent).toBe('已停止')
    expect(findButton(wrapper.element, '停止中…')).toBeUndefined()
    expect(findButton(wrapper.element, '开始时间线检测')).toBeTruthy()
    expect(calls.filter(([url]) => url.endsWith('/stop'))).toHaveLength(1)
    expect(calls.some(([url]) => url.endsWith('/finish'))).toBe(false)
    wrapper.unmount()
  })

  it('页面加载发现 running RTSP 会话自动进入运行视图并继续轮询', async () => {
    const { calls } = mockRtspFetch({
      list: () => response({
        total: 1, page: 1, page_size: 20,
        items: [rtspSession('session-rtsp-7', 'running', { events: [rtspEvent('evt-1')] })],
      }),
    })
    const { wrapper } = mountRtspPage()
    await flush()

    const rtspToggle = findButton(wrapper.element, 'RTSP 摄像头')
    expect(rtspToggle.classList.contains('active')).toBe(true)
    expect(rtspToggle.getAttribute('aria-pressed')).toBe('true')
    expect(wrapper.element.querySelector('.timeline-session-state').textContent).toBe('运行中')
    expect(wrapper.element.querySelector('.timeline-session-meta code').textContent).toBe('session-rtsp-7')
    expect(wrapper.element.querySelector('[data-review-id="evt-1"]')).not.toBeNull()
    expect(findButton(wrapper.element, '停止并完成会话')).toBeTruthy()
    expect(getUserMedia).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(calls.some(([url]) => url === '/timeline/sessions/session-rtsp-7')).toBe(true)
    wrapper.unmount()
  })

  it.each([
    ['running', 'connecting', '连接中'],
    ['running', 'running', '运行中'],
    ['running', 'reconnecting', '重连中'],
    ['stopping', 'stopping', '停止中'],
  ])('挂载 %s/%s 会话时状态徽章显示“%s”', async (status, rtspStatus, label) => {
    mockRtspFetch({
      list: () => response({
        total: 1, page: 1, page_size: 20,
        items: [rtspSession('session-rtsp-9', status, { rtsp_status: rtspStatus })],
      }),
    })
    const { wrapper } = mountRtspPage()
    await flush()
    expect(wrapper.element.querySelector('.timeline-session-state').textContent).toBe(label)
    if (status === 'stopping') {
      const stoppingButton = findButton(wrapper.element, '停止中…')
      expect(stoppingButton).toBeTruthy()
      expect(stoppingButton.disabled).toBe(true)
    }
    wrapper.unmount()
  })

  it('轮询返回 interrupted 会话时状态徽章显示“中断”', async () => {
    mockRtspFetch({
      get: () => response(rtspSession('session-rtsp-1', 'interrupted', { rtsp_status: null })),
    })
    const { wrapper } = mountRtspPage()
    await flush()
    clickButton(wrapper.element, 'RTSP 摄像头')
    await flush()
    clickButton(wrapper.element, '开始时间线检测')
    await flush()

    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(wrapper.element.querySelector('.timeline-session-state').textContent).toBe('中断')
    wrapper.unmount()
  })

  it('轮询失败按有界退避重试，超过上限后停止自动重试', async () => {
    let attempts = 0
    mockRtspFetch({
      get: () => {
        attempts += 1
        return Promise.reject(new TypeError('查询会话失败'))
      },
    })
    const { wrapper } = mountRtspPage()
    await flush()
    clickButton(wrapper.element, 'RTSP 摄像头')
    await flush()
    clickButton(wrapper.element, '开始时间线检测')
    await flush()

    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('将自动重试（1/3）')
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('将自动重试（2/3）')
    await vi.advanceTimersByTimeAsync(4000)
    await flush()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('将自动重试（3/3）')
    await vi.advanceTimersByTimeAsync(8000)
    await flush()
    expect(wrapper.element.querySelector('[role="alert"]').textContent).toContain('已停止自动重试')
    expect(attempts).toBe(4)

    await vi.advanceTimersByTimeAsync(20000)
    await flush()
    expect(attempts).toBe(4)
    wrapper.unmount()
  })

  it('挂载列表滞后返回不得抢占进行中的浏览器摄像头会话', async () => {
    const listDeferred = deferred()
    const { calls } = mockRtspFetch({
      list: () => listDeferred.promise,
      create: () => response(session('session-camera-1', 'running'), true, 201),
    })
    const { wrapper } = mountRtspPage()
    await flush()

    // 摄像头会话先行开始，列表请求仍在途
    clickButton(wrapper.element, '开始时间线检测')
    await flush()
    expect(getUserMedia).toHaveBeenCalledTimes(1)
    expect(wrapper.element.querySelector('.timeline-session-state').textContent).toBe('时间线检测中')

    // 列表此刻才返回一条运行中的 RTSP 会话：不得抢占来源与共享 activeSessionId
    listDeferred.resolve(response({
      total: 1, page: 1, page_size: 20, items: [rtspSession('session-rtsp-1', 'running')],
    }))
    await flush()

    const [cameraButton, rtspButton] = wrapper.element.querySelectorAll('.source-switch button')
    expect(cameraButton.getAttribute('aria-pressed')).toBe('true')
    expect(rtspButton.getAttribute('aria-pressed')).toBe('false')
    const meta = wrapper.element.querySelector('.timeline-session-meta').textContent
    expect(meta).toContain('session-camera-1')
    expect(meta).not.toContain('session-rtsp-1')
    expect(wrapper.element.querySelector('.timeline-session-state').textContent).toBe('时间线检测中')

    // 不得为被忽略的 RTSP 会话启动轮询
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(calls.some(([url]) => url === '/timeline/sessions/session-rtsp-1')).toBe(false)

    // 停止仍路由到摄像头收尾（stop + finish），不走 RTSP 单次停止
    clickButton(wrapper.element, '停止并完成会话')
    await flush()
    expect(calls.some(([url, options]) => url === '/timeline/sessions/session-camera-1/stop' && options.method === 'POST')).toBe(true)
    expect(calls.some(([url, options]) => url === '/timeline/sessions/session-camera-1/finish' && options.method === 'POST')).toBe(true)
    expect(calls.some(([url]) => url === '/timeline/sessions/session-rtsp-1/stop')).toBe(false)
    wrapper.unmount()
  })

  it('RTSP 启动响应晚于页面卸载时仍保留服务端会话', async () => {
    const startCall = deferred()
    const { calls } = mockRtspFetch({ start: () => startCall.promise })
    const { wrapper } = mountRtspPage()
    await flush()
    clickButton(wrapper.element, 'RTSP 摄像头')
    await flush()
    clickButton(wrapper.element, '开始时间线检测')
    await flush()
    wrapper.unmount()
    startCall.resolve(response(rtspSession('session-rtsp-late', 'running'), true, 201))
    await flush()
    expect(calls.some(([url]) => url === '/timeline/sessions/session-rtsp-late/stop')).toBe(false)
  })

  it('挂载列表滞后返回不得替换刚启动的新 RTSP 会话', async () => {
    const listDeferred = deferred()
    const { calls } = mockRtspFetch({ list: () => listDeferred.promise })
    const { wrapper } = mountRtspPage()
    await flush()
    clickButton(wrapper.element, 'RTSP 摄像头')
    await flush()
    clickButton(wrapper.element, '开始时间线检测')
    await flush()
    expect(wrapper.element.querySelector('.timeline-session-meta code').textContent).toBe('session-rtsp-1')

    listDeferred.resolve(response({
      total: 1, page: 1, page_size: 20,
      items: [rtspSession('session-rtsp-old', 'running')],
    }))
    await flush()

    expect(wrapper.element.querySelector('.timeline-session-meta code').textContent).toBe('session-rtsp-1')
    clickButton(wrapper.element, '停止并完成会话')
    await flush()
    expect(calls.some(([url]) => url === '/timeline/sessions/session-rtsp-1/stop')).toBe(true)
    expect(calls.some(([url]) => url === '/timeline/sessions/session-rtsp-old/stop')).toBe(false)
    expect(calls.some(([url]) => url === '/timeline/sessions/session-rtsp-old')).toBe(false)
    wrapper.unmount()
  })
})
