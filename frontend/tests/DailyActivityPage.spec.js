import { nextTick } from 'vue'
import DailyActivityPage from '../src/components/DailyActivityPage.vue'
import { flushPromises, mount } from './testUtils'

const LAST_JOB_KEY = 'dailyActivity:lastJobId'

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

function fetchResult(payload) {
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) return { ok: true, json: async () => dailyBehaviors() }
    return { ok: true, json: async () => payload }
  })
}

function response(payload, ok = true, status = 200) {
  return { ok, status, json: async () => payload }
}

afterEach(() => {
  localStorage.clear()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('renders confirmed activities and candidates', async () => {
  localStorage.setItem(LAST_JOB_KEY, 'j1')
  fetchResult({
    activities: [{ start: '09:00', end: '09:30', activity: '看书', kind: 'continuous', confidence: 'high' }],
    pending_candidates: [{ start: '09:35', end: '09:36', activity: '打电话', confidence: 'medium' }],
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const text = wrapper.element.textContent
  expect(text).toContain('09:00–09:30')
  expect(text).toContain('看书')
  expect(text).toContain('待确认')
  expect(text).toContain('打电话')
})

it('expands evidence frames and model text on row click', async () => {
  localStorage.setItem(LAST_JOB_KEY, 'j1')
  fetchResult({
    activities: [{
      start: '09:00', end: '09:30', activity: '看书', kind: 'continuous',
      confidence: 'high', evidence: '正在翻书', event_id: 'event-1',
    }],
    pending_candidates: [],
    unknown_intervals: [],
    evidence: [{
      id: 'ev-1', event_id: 'event-1', captured_offset: 30, frame_index: 0,
      time_precision: 'captured',
    }],
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  expect(wrapper.element.querySelector('.daily-evidence-panel')).toBeNull()
  wrapper.element.querySelector('.activity-row').click()
  await flushPromises()
  const panel = wrapper.element.querySelector('.daily-evidence-panel')
  expect(panel).not.toBeNull()
  expect(panel.textContent).toContain('正在翻书')
  expect(panel.querySelector('img').getAttribute('src')).toBe('/evidence/ev-1')
})

it('adopts a candidate into the timeline', async () => {
  localStorage.setItem(LAST_JOB_KEY, 'j1')
  fetchResult({
    activities: [{
      start: '09:00', end: '09:30', activity: '看书', kind: 'continuous',
      confidence: 'high', event_id: 'event-1',
    }],
    pending_candidates: [{
      start: '09:35', end: '09:36', activity: '打电话', kind: 'instant',
      confidence: 'medium', event_id: 'event-2',
    }],
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const adopt = [...wrapper.element.querySelectorAll('button')]
    .find((button) => button.textContent.includes('采纳'))
  adopt.click()
  await flushPromises()
  expect(wrapper.element.querySelectorAll('.candidate-item')).toHaveLength(0)
  expect(wrapper.element.querySelectorAll('.activity-row')).toHaveLength(2)
  expect(wrapper.element.querySelector('.daily-activities').textContent).toContain('打电话')
})

it('ignores a candidate from the sidebar', async () => {
  localStorage.setItem(LAST_JOB_KEY, 'j1')
  fetchResult({
    activities: [],
    pending_candidates: [{
      start: '09:35', end: '09:36', activity: '打电话', kind: 'instant',
      confidence: 'medium', event_id: 'event-2',
    }],
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const ignore = [...wrapper.element.querySelectorAll('button')]
    .find((button) => button.textContent.includes('忽略'))
  ignore.click()
  await flushPromises()
  expect(wrapper.element.querySelectorAll('.candidate-item')).toHaveLength(0)
  expect(wrapper.element.textContent).toContain('暂无待确认')
})

it('卸载时仍有一个在途状态请求，完成后也不会继续轮询', async () => {
  vi.useFakeTimers()
  localStorage.setItem(LAST_JOB_KEY, 'job-unmount')
  let resolveStatus
  let statusCalls = 0
  const statusResponse = new Promise((resolve) => { resolveStatus = resolve })
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.endsWith('/result')) return response({ detail: '尚未完成' }, false, 409)
    if (url.endsWith('/job-unmount')) {
      statusCalls += 1
      return statusResponse
    }
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(2000)
  expect(statusCalls).toBe(1)
  wrapper.unmount()
  resolveStatus(response({ job_id: 'job-unmount', status: 'running', progress: {} }))
  await vi.advanceTimersByTimeAsync(30000)
  expect(statusCalls).toBe(1)
})

it('旧任务恢复失败不会清除新提交任务的轮询', async () => {
  vi.useFakeTimers()
  localStorage.setItem(LAST_JOB_KEY, 'job-old')
  let resolveOldResult
  let newStatusCalls = 0
  const oldResult = new Promise((resolve) => { resolveOldResult = resolve })
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url === '/timeline/daily/jobs/job-old/result') return oldResult
    if (url === '/timeline/daily/detect') return response({ job_id: 'job-new', status: 'queued' })
    if (url === '/timeline/daily/jobs/job-new') {
      newStatusCalls += 1
      return response({ job_id: 'job-new', status: 'completed', progress: { processed: 1, total: 1 } })
    }
    if (url === '/timeline/daily/jobs/job-new/result') {
      return response({ activities: [{ event_id: 'new-event', activity: '新任务活动', start_offset: 0 }], pending_candidates: [] })
    }
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  const input = wrapper.element.querySelector('input[type="file"]')
  Object.defineProperty(input, 'files', {
    value: [new File(['video'], 'day.mp4', { type: 'video/mp4' })], configurable: true,
  })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-controls > button').click()
  await vi.advanceTimersByTimeAsync(0)
  resolveOldResult(response({ detail: '旧任务尚未完成' }, false, 409))
  await vi.advanceTimersByTimeAsync(2000)
  await vi.advanceTimersByTimeAsync(0)

  expect(newStatusCalls).toBeGreaterThanOrEqual(1)
  expect(wrapper.element.textContent).toContain('新任务活动')
  expect(wrapper.element.querySelector('.daily-job-id').textContent).toContain('job-new')
  expect(wrapper.element.querySelector('.daily-job-id').textContent).not.toContain('job-old')
  wrapper.unmount()
})

it('任务状态查询的临时失败会有限重试而不是永久停止', async () => {
  vi.useFakeTimers()
  localStorage.setItem(LAST_JOB_KEY, 'job-retry')
  let statusCalls = 0
  let resultCalls = 0
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url === '/timeline/daily/jobs/job-retry/result') {
      resultCalls += 1
      if (resultCalls === 1) return response({ detail: '尚未完成' }, false, 409)
      return response({ activities: [{ event_id: 'retry-event', activity: '重试后的活动', start_offset: 0 }], pending_candidates: [] })
    }
    if (url === '/timeline/daily/jobs/job-retry') {
      statusCalls += 1
      if (statusCalls === 1) return response({ detail: '临时网络错误' }, false, 500)
      return response({ job_id: 'job-retry', status: 'completed', progress: { processed: 1, total: 1 } })
    }
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(2000)
  await vi.advanceTimersByTimeAsync(30000)

  expect(statusCalls).toBeGreaterThanOrEqual(2)
  expect(wrapper.element.textContent).toContain('重试后的活动')
  wrapper.unmount()
})

it('新任务不会继承上一任务已采纳或忽略的候选决定', async () => {
  vi.useFakeTimers()
  const oldResult = {
    activities: [], unknown_intervals: [], evidence: [],
    pending_candidates: [
      { event_id: 'candidate-adopt', start: '09:35', end: '09:36', start_offset: 1, activity: '打电话' },
      { event_id: 'candidate-ignore', start: '09:40', end: '09:41', start_offset: 2, activity: '签收快递' },
    ],
  }
  const newResult = { activities: [], pending_candidates: [], unknown_intervals: [], evidence: [] }
  localStorage.setItem(LAST_JOB_KEY, 'job-old')
  global.fetch = vi.fn().mockImplementation(async (url) => {
    let payload = oldResult
    if (url === '/timeline/daily/detect') payload = { job_id: 'job-new', status: 'queued' }
    else if (url === '/timeline/daily/jobs/job-new') {
      payload = { job_id: 'job-new', status: 'completed', progress: { processed: 1, total: 1 } }
    } else if (url === '/timeline/daily/jobs/job-new/result') payload = newResult
    return { ok: true, json: async () => payload }
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.candidate-item:first-child .ui-button-primary').click()
  wrapper.element.querySelector('.candidate-item:last-child .ui-button-ghost').click()
  await vi.advanceTimersByTimeAsync(0)
  expect(wrapper.element.querySelectorAll('.activity-row')).toHaveLength(1)

  const input = wrapper.element.querySelector('input[type="file"]')
  Object.defineProperty(input, 'files', {
    value: [new File(['video'], 'day.mp4', { type: 'video/mp4' })], configurable: true,
  })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-controls > button').click()
  await vi.advanceTimersByTimeAsync(2000)
  await vi.advanceTimersByTimeAsync(0)

  expect(wrapper.element.querySelectorAll('.candidate-item')).toHaveLength(0)
  expect(wrapper.element.querySelectorAll('.activity-row')).toHaveLength(0)
  expect(wrapper.element.querySelector('.daily-activities').textContent).not.toContain('打电话')
  expect(wrapper.element.querySelector('.daily-activities').textContent).not.toContain('签收快递')
  wrapper.unmount()
})

it('新摄像头会话不会继承上一会话的候选决定', async () => {
  vi.useFakeTimers()
  let sessionCount = 0
  const candidateResult = {
    activities: [], evidence: [], unknown_intervals: [],
    pending_candidates: [{ event_id: 'camera-candidate', activity: '旧会话活动', start_offset: 0 }],
    next_window: { segment_seconds: 5, fps: 1 },
  }
  const emptyResult = {
    activities: [], pending_candidates: [], evidence: [], unknown_intervals: [],
    next_window: { segment_seconds: 5, fps: 1 },
  }
  global.fetch = vi.fn().mockImplementation(async (url, options = {}) => {
    if (url.startsWith('/behaviors')) return response(dailyBehaviors())
    if (url === '/timeline/sessions') {
      sessionCount += 1
      return response({ id: `session-${sessionCount}`, status: 'running' })
    }
    if (url === '/timeline/daily/camera/segment') {
      return response(options.body.get('session_id') === 'session-1' ? candidateResult : emptyResult)
    }
    if (url === '/timeline/daily/sessions/session-1') return response(candidateResult)
    if (url === '/timeline/daily/sessions/session-2') return response(emptyResult)
    if (url.endsWith('/stop')) return response({ status: 'stopping' })
    if (url.endsWith('/finish')) return response({ status: 'completed' })
    return response({ status: 'running' })
  })
  vi.stubGlobal('navigator', {
    mediaDevices: {
      getUserMedia: vi.fn().mockImplementation(async () => {
        const track = { stop: vi.fn(), addEventListener: vi.fn() }
        return { getTracks: () => [track], getVideoTracks: () => [track] }
      }),
    },
  })
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() })
  vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((callback) => {
    callback(new Blob(['jpeg'], { type: 'image/jpeg' }))
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await vi.advanceTimersByTimeAsync(0)
  const video = wrapper.element.querySelector('.daily-camera-preview')
  Object.defineProperties(video, {
    readyState: { value: 2, configurable: true },
    videoWidth: { value: 640, configurable: true },
    videoHeight: { value: 480, configurable: true },
  })

  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(5000)
  wrapper.element.querySelector('.candidate-item .ui-button-primary').click()
  await vi.advanceTimersByTimeAsync(0)
  expect(wrapper.element.textContent).toContain('旧会话活动')
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(0)

  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(5000)
  expect(sessionCount).toBe(2)
  expect(wrapper.element.querySelectorAll('.activity-row')).toHaveLength(0)
  expect(wrapper.element.textContent).not.toContain('旧会话活动')
  wrapper.unmount()
})

it('失败任务显示任务信息并在重新选择视频后重试', async () => {
  vi.useFakeTimers()
  localStorage.setItem(LAST_JOB_KEY, 'job-failed')
  let oldStatusCalls = 0
  let newStatusCalls = 0
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url === '/timeline/daily/jobs/job-failed/result') return response({ detail: '尚未完成' }, false, 409)
    if (url === '/timeline/daily/jobs/job-failed') {
      oldStatusCalls += 1
      return response({
        job_id: 'job-failed', status: 'failed', progress: { processed: 2, total: 5 },
        error_detail: '服务重启导致任务中断\nTraceback: 内部路径不应显示',
      })
    }
    if (url === '/timeline/daily/detect') return response({ job_id: 'job-new', status: 'queued' })
    if (url === '/timeline/daily/jobs/job-new') {
      newStatusCalls += 1
      return response({ job_id: 'job-new', status: 'completed', progress: { processed: 1, total: 1 } })
    }
    if (url === '/timeline/daily/jobs/job-new/result') {
      return response({ activities: [{ event_id: 'new-event', activity: '重试成功活动', start_offset: 0 }], pending_candidates: [] })
    }
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(2000)

  expect(wrapper.element.querySelector('.daily-job-id').textContent).toContain('job-failed')
  expect(wrapper.element.querySelector('.daily-job-status').textContent).toContain('失败')
  expect(wrapper.element.querySelector('.daily-error').textContent).toContain('服务重启导致任务中断')
  expect(wrapper.element.querySelector('.daily-error').textContent).not.toContain('Traceback')
  const retry = wrapper.element.querySelector('.daily-controls > button')
  expect(retry.textContent).toContain('重新检测')
  expect(retry.disabled).toBe(true)
  expect(wrapper.element.querySelector('.daily-retry-help').textContent).toContain('重新选择原视频')

  const input = wrapper.element.querySelector('input[type="file"]')
  Object.defineProperty(input, 'files', {
    value: [new File(['video'], 'retry.mp4', { type: 'video/mp4' })], configurable: true,
  })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  await vi.advanceTimersByTimeAsync(0)
  retry.click()
  await vi.advanceTimersByTimeAsync(2000)

  expect(localStorage.getItem(LAST_JOB_KEY)).toBe('job-new')
  expect(oldStatusCalls).toBe(1)
  expect(newStatusCalls).toBeGreaterThanOrEqual(1)
  expect(wrapper.element.querySelector('.daily-job-id').textContent).toContain('job-new')
  expect(wrapper.element.textContent).toContain('重试成功活动')
  wrapper.unmount()
})

it('选择文件使用 ui-button 触发器并隐藏原生文件输入', async () => {
  fetchResult({ activities: [], pending_candidates: [] })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const input = wrapper.element.querySelector('input[type="file"]')
  expect(input.classList.contains('visually-hidden')).toBe(true)
  expect(input.getAttribute('tabindex')).toBe('-1')
  const trigger = Array.from(wrapper.element.querySelectorAll('.daily-controls button'))
    .find((button) => button.textContent.trim() === '选择文件')
  expect(trigger).toBeTruthy()
  expect(trigger.className).toContain('ui-button')
  wrapper.unmount()
})

it('点击选择文件触发隐藏输入并回显文件名，已选文件后可更换', async () => {
  fetchResult({ activities: [], pending_candidates: [] })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const input = wrapper.element.querySelector('input[type="file"]')
  const clickSpy = vi.spyOn(input, 'click')
  const findTrigger = () => Array.from(wrapper.element.querySelectorAll('.daily-controls button'))
    .find((button) => button.textContent.trim() === '选择文件' || button.textContent.trim() === '更换视频')

  findTrigger().click()
  expect(clickSpy).toHaveBeenCalled()

  Object.defineProperty(input, 'files', {
    value: [new File(['video'], '白天.mp4', { type: 'video/mp4' })], configurable: true,
  })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  await flushPromises()
  expect(wrapper.element.textContent).toContain('白天.mp4')
  expect(findTrigger().textContent.trim()).toBe('更换视频')
  wrapper.unmount()
})

it('复制任务 ID 成功和失败都有明确反馈', async () => {
  localStorage.setItem(LAST_JOB_KEY, 'job-copy')
  fetchResult({ activities: [], pending_candidates: [] })
  const writeText = vi.fn().mockResolvedValueOnce().mockRejectedValueOnce(new Error('denied'))
  vi.stubGlobal('navigator', { clipboard: { writeText } })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()

  const copy = wrapper.element.querySelector('.daily-job-copy')
  copy.click()
  await flushPromises()
  expect(writeText).toHaveBeenNthCalledWith(1, 'job-copy')
  expect(wrapper.element.querySelector('.daily-copy-feedback').textContent).toContain('已复制')

  copy.click()
  await flushPromises()
  expect(writeText).toHaveBeenNthCalledWith(2, 'job-copy')
  expect(wrapper.element.querySelector('.daily-copy-feedback').textContent).toContain('手动复制')
  expect(wrapper.element.querySelector('.daily-job-id code').textContent).toBe('job-copy')
  wrapper.unmount()
})

it('未知区间优先显示时钟时间并兼容旧 offset 响应', async () => {
  localStorage.setItem(LAST_JOB_KEY, 'job-unknown-clock')
  fetchResult({
    activities: [], pending_candidates: [],
    unknown_intervals: [
      { window_id: 'clock', start: '09:00:00', end: '09:00:05', start_offset: 0, end_offset: 5 },
      { window_id: 'legacy', start_offset: 10, end_offset: 15 },
    ],
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()

  expect(wrapper.element.textContent).toContain('09:00:00–09:00:05')
  expect(wrapper.element.textContent).toContain('10–15')
  const pills = [...wrapper.element.querySelectorAll('.activity-row .status-pill')]
    .map((element) => element.textContent.trim())
  expect(pills).toEqual(['未知', '未知'])
  wrapper.unmount()
})

it('摄像头模式的预览元素绑定采集引用，启动后不报错', async () => {
  fetchResult({ activities: [], pending_candidates: [] })
  const track = { stop: vi.fn(), addEventListener: vi.fn() }
  const stream = { getTracks: vi.fn(() => [track]), getVideoTracks: vi.fn(() => [track]) }
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(stream) } })
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const cameraTab = [...wrapper.element.querySelectorAll('button')]
    .find((button) => button.textContent.trim() === '本机摄像头')
  cameraTab.click()
  await flushPromises()
  const start = [...wrapper.element.querySelectorAll('.daily-camera-actions button')]
    .find((button) => button.textContent.trim() === '开始检测')
  start.click()
  await flushPromises()
  await flushPromises()

  expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledWith({ video: true, audio: false })
  const error = wrapper.element.querySelector('.daily-error')
  expect(error?.textContent ?? '').not.toContain('Cannot set properties')
  const video = wrapper.element.querySelector('.daily-camera-preview')
  expect(video.srcObject).toBe(stream)
  wrapper.unmount()
})

it('摄像头启动、运行和收尾期间禁用检测方式切换', async () => {
  fetchResult({ activities: [], pending_candidates: [] })
  const track = { stop: vi.fn(), addEventListener: vi.fn() }
  const stream = { getTracks: vi.fn(() => [track]), getVideoTracks: vi.fn(() => [track]) }
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(stream) } })
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await flushPromises()
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await flushPromises()
  await flushPromises()

  const modeButtons = wrapper.element.querySelectorAll('.daily-mode-switch button')
  expect([...modeButtons].every((button) => button.disabled)).toBe(true)
  wrapper.unmount()
})

it('延长分析窗口期间仍每 10 秒发送心跳，收尾后停止心跳', async () => {
  vi.useFakeTimers()
  const calls = []
  global.fetch = vi.fn().mockImplementation(async (url, options = {}) => {
    calls.push([url, options])
    let payload = {}
    if (url.startsWith('/behaviors')) payload = dailyBehaviors()
    else if (url === '/timeline/sessions') payload = { id: 'session-live', status: 'running' }
    else if (url === '/timeline/daily/camera/segment') {
      payload = { id: 'session-live', status: 'running', next_window: { segment_seconds: 40, fps: 0.5 } }
    } else if (url.endsWith('/stop')) payload = { id: 'session-live', status: 'stopping' }
    else if (url.endsWith('/finish')) payload = { id: 'session-live', status: 'completed' }
    else payload = { id: 'session-live', status: 'running' }
    return { ok: true, json: async () => payload }
  })
  const track = { stop: vi.fn(), addEventListener: vi.fn() }
  const stream = { getTracks: vi.fn(() => [track]), getVideoTracks: vi.fn(() => [track]) }
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(stream) } })
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() })
  vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((callback) => {
    callback(new Blob(['jpeg'], { type: 'image/jpeg' }))
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await vi.advanceTimersByTimeAsync(0)
  const video = wrapper.element.querySelector('.daily-camera-preview')
  Object.defineProperties(video, {
    readyState: { value: 2, configurable: true },
    videoWidth: { value: 640, configurable: true },
    videoHeight: { value: 480, configurable: true },
  })
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(35000)
  await vi.advanceTimersByTimeAsync(0)

  const heartbeats = calls.filter(([url]) => url.endsWith('/heartbeat'))
  expect(heartbeats.length).toBeGreaterThanOrEqual(3)
  expect(heartbeats.at(-1)[1].body).toContain('last_allocated_end')

  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(0)
  const countAfterFinish = calls.filter(([url]) => url.endsWith('/heartbeat')).length
  await vi.advanceTimersByTimeAsync(20000)
  expect(calls.filter(([url]) => url.endsWith('/heartbeat'))).toHaveLength(countAfterFinish)
  wrapper.unmount()
})

it('跳过窗口和完成会话后刷新尾部未知区间', async () => {
  vi.useFakeTimers()
  const calls = []
  let summaryCalls = 0
  global.fetch = vi.fn().mockImplementation(async (url, options = {}) => {
    calls.push([url, options])
    let payload = { id: 'session-live', status: 'running' }
    if (url.startsWith('/behaviors')) {
      payload = dailyBehaviors()
    } else if (url === '/timeline/daily/sessions/session-live') {
      summaryCalls += 1
      payload = {
        id: 'session-live', status: summaryCalls > 1 ? 'completed' : 'running',
        activities: [], pending_candidates: [], evidence: [],
        next_window: { segment_seconds: 5, fps: 1 },
        unknown_intervals: [{
          window_id: `unknown-${summaryCalls}`, start_offset: 0, end_offset: 5,
          error_detail: summaryCalls > 1 ? '窗口已分配但未返回结果' : '没有有效帧',
        }],
      }
    } else if (url.endsWith('/stop')) payload = { id: 'session-live', status: 'stopping' }
    else if (url.endsWith('/finish')) payload = { id: 'session-live', status: 'completed' }
    return { ok: true, json: async () => payload }
  })
  const track = { stop: vi.fn(), addEventListener: vi.fn() }
  const stream = { getTracks: vi.fn(() => [track]), getVideoTracks: vi.fn(() => [track]) }
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(stream) } })
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(6000)

  expect(summaryCalls).toBeGreaterThanOrEqual(1)
  expect(wrapper.element.textContent).toContain('没有有效帧')

  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(0)
  expect(summaryCalls).toBeGreaterThanOrEqual(2)
  expect(wrapper.element.textContent).toContain('窗口已分配但未返回结果')
  wrapper.unmount()
})

function mockDailyCameraMedia() {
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
}

function primeCameraPreview(wrapper) {
  const video = wrapper.element.querySelector('.daily-camera-preview')
  Object.defineProperties(video, {
    readyState: { value: 2, configurable: true },
    videoWidth: { value: 640, configurable: true },
    videoHeight: { value: 480, configurable: true },
  })
}

it('自适应窗口建议不会带入下一会话的基础参数', async () => {
  vi.useFakeTimers()
  mockDailyCameraMedia()
  const sessionBodies = []
  let sessionCount = 0
  global.fetch = vi.fn().mockImplementation(async (url, options = {}) => {
    if (url.startsWith('/behaviors')) return response(dailyBehaviors())
    if (url === '/timeline/sessions') {
      sessionCount += 1
      sessionBodies.push(JSON.parse(options.body))
      return response({ id: `session-${sessionCount}`, status: 'running' })
    }
    if (url === '/timeline/daily/camera/segment') {
      return response({
        id: `session-${sessionCount}`, status: 'running',
        activities: [], pending_candidates: [], evidence: [], unknown_intervals: [],
        next_window: { segment_seconds: 40, fps: 0.5 },
      })
    }
    if (/\/timeline\/daily\/sessions\/session-\d+$/.test(url)) {
      return response({
        id: `session-${sessionCount}`, status: 'completed',
        activities: [], pending_candidates: [], evidence: [], unknown_intervals: [],
        next_window: { segment_seconds: 40, fps: 0.5 },
      })
    }
    if (url.endsWith('/stop')) return response({ status: 'stopping' })
    if (url.endsWith('/finish')) return response({ status: 'completed' })
    return response({ status: 'running' })
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await vi.advanceTimersByTimeAsync(0)
  primeCameraPreview(wrapper)
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(5000)
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(0)

  expect(sessionBodies).toHaveLength(2)
  expect(sessionBodies[0].segment).toBe(5)
  expect(sessionBodies[1].segment).toBe(5)
  expect(sessionBodies[1].fps).toBe(1)
  wrapper.unmount()
})

it('候选并入正式事件后不再重复展示旧候选快照', async () => {
  vi.useFakeTimers()
  mockDailyCameraMedia()
  let windowCount = 0
  const candidateResult = {
    activities: [], evidence: [], unknown_intervals: [],
    pending_candidates: [{
      event_id: 'camera-candidate', activity: '打电话',
      start: '09:00:00', end: '09:00:05', start_offset: 0, end_offset: 5,
    }],
    next_window: { segment_seconds: 5, fps: 1 },
  }
  const mergedResult = {
    activities: [{
      event_id: 'merged-event', activity: '打电话',
      start: '09:00:00', end: '09:00:10', start_offset: 0, end_offset: 10,
    }],
    pending_candidates: [], evidence: [], unknown_intervals: [],
    next_window: { segment_seconds: 5, fps: 1 },
  }
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) return response(dailyBehaviors())
    if (url === '/timeline/sessions') return response({ id: 'session-1', status: 'running' })
    if (url === '/timeline/daily/camera/segment') {
      windowCount += 1
      return response(windowCount === 1 ? candidateResult : mergedResult)
    }
    if (url === '/timeline/daily/sessions/session-1') return response(mergedResult)
    if (url.endsWith('/stop')) return response({ status: 'stopping' })
    if (url.endsWith('/finish')) return response({ status: 'completed' })
    return response({ status: 'running' })
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await vi.advanceTimersByTimeAsync(0)
  primeCameraPreview(wrapper)
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(5000)
  wrapper.element.querySelector('.candidate-item .ui-button-primary').click()
  await vi.advanceTimersByTimeAsync(0)
  expect(wrapper.element.querySelectorAll('.activity-row')).toHaveLength(1)

  await vi.advanceTimersByTimeAsync(5000)
  const rows = wrapper.element.querySelectorAll('.activity-row')
  expect(rows).toHaveLength(1)
  expect(rows[0].textContent).toContain('打电话')
  wrapper.unmount()
})

it('finish 失败后停止心跳，不泄漏计时器', async () => {
  vi.useFakeTimers()
  mockDailyCameraMedia()
  const calls = []
  global.fetch = vi.fn().mockImplementation(async (url, options = {}) => {
    calls.push([url, options])
    let payload = { id: 'session-live', status: 'running' }
    if (url.startsWith('/behaviors')) payload = dailyBehaviors()
    else if (url === '/timeline/sessions') payload = { id: 'session-live', status: 'running' }
    else if (url === '/timeline/daily/camera/segment') {
      payload = {
        id: 'session-live', status: 'running',
        activities: [], pending_candidates: [], evidence: [], unknown_intervals: [],
        next_window: { segment_seconds: 5, fps: 1 },
      }
    } else if (url.endsWith('/stop')) payload = { id: 'session-live', status: 'stopping' }
    else if (url.endsWith('/finish')) return response({ detail: 'finish 失败，请重试' }, false, 500)
    return { ok: true, json: async () => payload }
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await vi.advanceTimersByTimeAsync(0)
  primeCameraPreview(wrapper)
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(25000)
  const beatsBefore = calls.filter(([url]) => url.endsWith('/heartbeat')).length
  expect(beatsBefore).toBeGreaterThanOrEqual(2)

  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(0)
  await vi.advanceTimersByTimeAsync(30000)
  expect(calls.filter(([url]) => url.endsWith('/heartbeat'))).toHaveLength(beatsBefore)
  expect(wrapper.element.querySelector('.daily-error').textContent).toContain('finish 失败')
  wrapper.unmount()
})

it('同 ID 详情随结果刷新，事件消失时关闭', async () => {
  vi.useFakeTimers()
  mockDailyCameraMedia()
  let windowCount = 0
  const activityResult = (evidence) => ({
    activities: [{
      event_id: 'event-1', activity: '看书', kind: 'continuous', confidence: 'high',
      start: '09:00', end: '09:30', evidence,
    }],
    pending_candidates: [], unknown_intervals: [],
    evidence: [{
      id: 'ev-1', event_id: 'event-1', captured_offset: 30, frame_index: 0,
      time_precision: 'captured',
    }],
    next_window: { segment_seconds: 5, fps: 1 },
  })
  const results = [
    activityResult('第一版证据'),
    activityResult('第二版证据'),
    {
      activities: [], pending_candidates: [], unknown_intervals: [], evidence: [],
      next_window: { segment_seconds: 5, fps: 1 },
    },
    activityResult('第三版证据'),
  ]
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) return response(dailyBehaviors())
    if (url === '/timeline/sessions') return response({ id: 'session-1', status: 'running' })
    if (url === '/timeline/daily/camera/segment') {
      windowCount += 1
      return response(results[Math.min(windowCount - 1, results.length - 1)])
    }
    if (url === '/timeline/daily/sessions/session-1') return response(results[Math.min(windowCount - 1, results.length - 1)])
    if (url.endsWith('/stop')) return response({ status: 'stopping' })
    if (url.endsWith('/finish')) return response({ status: 'completed' })
    return response({ status: 'running' })
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await vi.advanceTimersByTimeAsync(0)
  primeCameraPreview(wrapper)
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(5000)

  wrapper.element.querySelector('.activity-row').click()
  await vi.advanceTimersByTimeAsync(0)
  expect(wrapper.element.querySelector('.daily-evidence-panel').textContent).toContain('第一版证据')

  await vi.advanceTimersByTimeAsync(5000)
  const panel = wrapper.element.querySelector('.daily-evidence-panel')
  expect(panel).not.toBeNull()
  expect(panel.textContent).toContain('第二版证据')
  expect(panel.textContent).not.toContain('第一版证据')

  await vi.advanceTimersByTimeAsync(5000)
  expect(wrapper.element.querySelector('.daily-evidence-panel')).toBeNull()

  // 事件重新出现时不得凭残留选中 ID 自动重开详情，必须由用户再次点选。
  await vi.advanceTimersByTimeAsync(5000)
  expect(wrapper.element.querySelector('.activity-row')).not.toBeNull()
  expect(wrapper.element.querySelector('.daily-evidence-panel')).toBeNull()
  wrapper.unmount()
})

it('其他标签页覆盖共享任务键后本页轮询继续完成', async () => {
  vi.useFakeTimers()
  localStorage.setItem(LAST_JOB_KEY, 'job-shared')
  let statusCalls = 0
  let resultCalls = 0
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url === '/timeline/daily/jobs/job-shared/result') {
      resultCalls += 1
      if (resultCalls === 1) return response({ detail: '尚未完成' }, false, 409)
      return response({
        activities: [{ event_id: 'shared-event', activity: '共享键活动', start_offset: 0 }],
        pending_candidates: [],
      })
    }
    if (url === '/timeline/daily/jobs/job-shared') {
      statusCalls += 1
      if (statusCalls === 1) {
        // 模拟另一标签页开始新任务、改写共享键
        localStorage.setItem(LAST_JOB_KEY, 'other-tab-job')
        return response({ job_id: 'job-shared', status: 'running', progress: { processed: 0, total: 1 } })
      }
      return response({ job_id: 'job-shared', status: 'completed', progress: { processed: 1, total: 1 } })
    }
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(2000)
  await vi.advanceTimersByTimeAsync(2000)

  expect(statusCalls).toBeGreaterThanOrEqual(2)
  expect(wrapper.element.textContent).toContain('共享键活动')
  wrapper.unmount()
})

it('离线任务按接口默认并发提交 workers=4', async () => {
  vi.useFakeTimers()
  let detectBody = null
  global.fetch = vi.fn().mockImplementation(async (url, options = {}) => {
    if (url === '/timeline/daily/detect') {
      detectBody = options.body
      return response({ job_id: 'job-workers', status: 'queued' })
    }
    if (url === '/timeline/daily/jobs/job-workers') {
      return response({ job_id: 'job-workers', status: 'completed', progress: { processed: 1, total: 1 } })
    }
    if (url === '/timeline/daily/jobs/job-workers/result') {
      return response({ activities: [], pending_candidates: [] })
    }
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  const input = wrapper.element.querySelector('input[type="file"]')
  Object.defineProperty(input, 'files', {
    value: [new File(['video'], 'day.mp4', { type: 'video/mp4' })], configurable: true,
  })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-controls > button').click()
  await vi.advanceTimersByTimeAsync(0)

  expect(detectBody.get('workers')).toBe('4')
  wrapper.unmount()
})

it('页头使用共享 page-intro 结构', async () => {
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) return response(dailyBehaviors())
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const intro = wrapper.element.querySelector('section.page-intro')
  expect(intro).not.toBeNull()
  expect(intro.getAttribute('aria-labelledby')).toBe('daily-activity-title')
  expect(intro.querySelector('h1#daily-activity-title').textContent).toBe('全天时间线')
  const desc = [...intro.children].find((el) => el.tagName === 'P')
  expect(desc.textContent).toBe('上传视频或使用摄像头，生成全天活动摘要。')
  wrapper.unmount()
})

it('检测区包在共享 panel 卡片中', async () => {
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) return response(dailyBehaviors())
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const panel = [...wrapper.element.querySelectorAll('.panel')].find(
    (el) => el.querySelector('.panel-header h2')?.textContent === '开始检测',
  )
  expect(panel).toBeTruthy()
  const modeSwitch = panel.querySelector('.daily-mode-switch')
  expect(modeSwitch.closest('.panel-header')).toBe(panel.querySelector('.panel-header'))
  const start = panel.querySelector('.panel-body .daily-controls > button')
  expect(start).not.toBeNull()
  expect(start.closest('.panel-body')).toBe(panel.querySelector('.panel-body'))
  wrapper.unmount()
})

it('时间线与待确认是共享 panel 卡片并使用共享空状态', async () => {
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) return response(dailyBehaviors())
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const activities = wrapper.element.querySelector('.daily-activities')
  const sidebar = wrapper.element.querySelector('.candidate-sidebar')
  expect(activities.classList.contains('panel')).toBe(true)
  expect(sidebar.classList.contains('panel')).toBe(true)
  expect(activities.querySelector('.panel-header h2').textContent).toBe('时间线')
  expect(sidebar.querySelector('.panel-header h2').textContent).toBe('待确认')
  const empty = activities.querySelector('.empty-state')
  expect(empty).not.toBeNull()
  expect(empty.querySelector('h3').textContent).toBe('还没有活动记录')
  expect(empty.querySelector('p').textContent).toBe('上传视频或开启摄像头后开始检测。')
  const compact = sidebar.querySelector('.empty-state.is-compact')
  expect(compact).not.toBeNull()
  expect(compact.textContent).toContain('暂无待确认')
  expect(wrapper.element.querySelector('.daily-empty')).toBeNull()
  wrapper.unmount()
})

it('标题下方展示将要检测的行为 chips', async () => {
  const behaviors = [
    { id: 'b1', name: '写作业', enabled: true },
    { id: 'b2', name: '一个非常长的自定义行为名称用于验证换行不裁切效果', enabled: true },
    { id: 'b3', name: '自定义行为', enabled: true },
  ]
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) return response(behaviors)
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const chips = wrapper.element.querySelector('.daily-behavior-chips')
  expect(chips).not.toBeNull()
  expect(chips.querySelector('.daily-behavior-chips-label').textContent).toBe('将要检测的行为')
  const chipTexts = [...chips.querySelectorAll('.daily-behavior-chip')].map((el) => el.textContent)
  expect(chipTexts).toEqual([
    '写作业',
    '一个非常长的自定义行为名称用于验证换行不裁切效果',
    '自定义行为',
  ])
  const header = wrapper.element.querySelector('.page-intro')
  expect(header.compareDocumentPosition(chips) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(wrapper.element.querySelector('.daily-behavior-limit-warning')).toBeNull()
  wrapper.unmount()
})

it('开始检测后标签切换为检测的行为', async () => {
  vi.useFakeTimers()
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) return response(dailyBehaviors())
    if (url === '/timeline/daily/detect') return response({ job_id: 'job-label', status: 'queued' })
    if (url === '/timeline/daily/jobs/job-label') {
      return response({
        job_id: 'job-label', status: 'failed', progress: { processed: 0, total: 1 },
        error_detail: '分析失败',
      })
    }
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  expect(wrapper.element.querySelector('.daily-behavior-chips-label').textContent).toBe('将要检测的行为')
  const input = wrapper.element.querySelector('input[type="file"]')
  Object.defineProperty(input, 'files', {
    value: [new File(['video'], 'day.mp4', { type: 'video/mp4' })], configurable: true,
  })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  await vi.advanceTimersByTimeAsync(0)
  wrapper.element.querySelector('.daily-controls > button').click()
  await vi.advanceTimersByTimeAsync(0)
  expect(wrapper.element.querySelector('.daily-behavior-chips-label').textContent).toBe('检测的行为')
  await vi.advanceTimersByTimeAsync(2000)
  expect(wrapper.element.querySelector('.daily-behavior-chips-label').textContent).toBe('检测的行为')
  wrapper.unmount()
})

it('启用行为超过 8 个时提示精简并禁用开始按钮', async () => {
  const nine = [...dailyBehaviors(), { id: 'b9', name: '第九个行为', enabled: true }]
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) return response(nine)
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const warning = wrapper.element.querySelector('.daily-behavior-limit-warning')
  expect(warning).not.toBeNull()
  expect(warning.textContent).toContain('启用中的行为超过 8 个（9 个），请到行为管理精简后再检测')
  const input = wrapper.element.querySelector('input[type="file"]')
  Object.defineProperty(input, 'files', {
    value: [new File(['video'], 'day.mp4', { type: 'video/mp4' })], configurable: true,
  })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  await flushPromises()
  expect(wrapper.element.querySelector('.daily-controls > button').disabled).toBe(true)
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await flushPromises()
  expect(wrapper.element.querySelector('.daily-camera-actions button').disabled).toBe(true)
  wrapper.unmount()
})

it('无启用行为时提示并禁用开始按钮', async () => {
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) return response([])
    return response({})
  })
  const wrapper = mount(DailyActivityPage)
  await flushPromises()
  const warning = wrapper.element.querySelector('.daily-behavior-limit-warning')
  expect(warning).not.toBeNull()
  expect(warning.textContent).toContain('暂无启用中的行为，请到行为管理启用后再检测')
  const input = wrapper.element.querySelector('input[type="file"]')
  Object.defineProperty(input, 'files', {
    value: [new File(['video'], 'day.mp4', { type: 'video/mp4' })], configurable: true,
  })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  await flushPromises()
  expect(wrapper.element.querySelector('.daily-controls > button').disabled).toBe(true)
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await flushPromises()
  expect(wrapper.element.querySelector('.daily-camera-actions button').disabled).toBe(true)
  wrapper.unmount()
})

it('开始检测前行为数变化时摄像头路径复查并报错', async () => {
  vi.useFakeTimers()
  const nine = [...dailyBehaviors(), { id: 'b9', name: '第九个行为', enabled: true }]
  let behaviorCalls = 0
  let sessionCreated = false
  global.fetch = vi.fn().mockImplementation(async (url) => {
    if (url.startsWith('/behaviors')) {
      behaviorCalls += 1
      return response(behaviorCalls === 1 ? dailyBehaviors() : nine)
    }
    if (url === '/timeline/sessions') {
      sessionCreated = true
      return response({ id: 'session-x', status: 'running' })
    }
    return response({})
  })
  vi.stubGlobal('navigator', {
    mediaDevices: {
      getUserMedia: vi.fn().mockImplementation(async () => {
        const track = { stop: vi.fn(), addEventListener: vi.fn() }
        return { getTracks: () => [track], getVideoTracks: () => [track] }
      }),
    },
  })
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() })
  vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((callback) => {
    callback(new Blob(['jpeg'], { type: 'image/jpeg' }))
  })
  const wrapper = mount(DailyActivityPage)
  await vi.advanceTimersByTimeAsync(0)
  expect(wrapper.element.querySelector('.daily-behavior-limit-warning')).toBeNull()
  wrapper.element.querySelector('.daily-mode-switch button:nth-child(2)').click()
  await vi.advanceTimersByTimeAsync(0)
  const video = wrapper.element.querySelector('.daily-camera-preview')
  Object.defineProperties(video, {
    readyState: { value: 2, configurable: true },
    videoWidth: { value: 640, configurable: true },
    videoHeight: { value: 480, configurable: true },
  })
  wrapper.element.querySelector('.daily-camera-actions button').click()
  await vi.advanceTimersByTimeAsync(0)
  expect(sessionCreated).toBe(false)
  expect(wrapper.element.textContent).toContain('启用中的行为超过 8 个（9 个），请到行为管理精简后再检测')
  wrapper.unmount()
})

function dailyRtspSource() {
  return {
    configured: true,
    url: 'rtsp://192.0.2.10:554/live',
    username_masked: 'ad***in',
    has_password: true,
    password_masked: '********',
    note: '客厅摄像头',
  }
}

function dailyRtspResult(id = 'daily-rtsp-1', status = 'running', overrides = {}) {
  return {
    id,
    session_id: id,
    status,
    source: 'daily_rtsp_camera',
    rtsp_status: status === 'running' ? 'running' : (status === 'stopping' ? 'stopping' : null),
    activities: [],
    pending_candidates: [],
    unknown_intervals: [],
    evidence: [],
    next_window: { segment_seconds: 15, fps: 1 },
    timezone: 'Asia/Shanghai',
    ...overrides,
  }
}

function dailyRtspDeferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

function mockDailyRtspFetch(handlers = {}) {
  const calls = []
  const fetchMock = vi.fn().mockImplementation((url, options = {}) => {
    calls.push([url, options])
    if (url.startsWith('/behaviors')) {
      return Promise.resolve(response(handlers.behaviors ? handlers.behaviors() : dailyBehaviors()))
    }
    if (url === '/timeline/rtsp/source') {
      return Promise.resolve(handlers.source ? handlers.source() : response(dailyRtspSource()))
    }
    if (url.startsWith('/timeline/sessions?')) {
      return Promise.resolve(handlers.list
        ? handlers.list()
        : response({ total: 0, page: 1, page_size: 20, items: [] }))
    }
    if (url === '/timeline/daily/rtsp' && options.method === 'POST') {
      return Promise.resolve(handlers.start
        ? handlers.start(JSON.parse(options.body))
        : response(dailyRtspResult(), true, 201))
    }
    if (url === '/timeline/sessions' && options.method === 'POST') {
      return Promise.resolve(handlers.create
        ? handlers.create(JSON.parse(options.body))
        : response({ id: 'session-camera-1', status: 'running' }, true, 201))
    }
    if (url === '/timeline/daily/detect' && options.method === 'POST') {
      return Promise.resolve(handlers.detect
        ? handlers.detect(options.body)
        : response({ job_id: 'job-upload', status: 'queued' }))
    }
    if (url === '/timeline/daily/camera/segment') {
      return Promise.resolve(response(dailyRtspResult('session-camera-1')))
    }
    const dailyResultMatch = url.match(/^\/timeline\/daily\/jobs\/([^/]+)\/result$/)
    if (dailyResultMatch) {
      return Promise.resolve(handlers.jobResult
        ? handlers.jobResult(dailyResultMatch[1])
        : response({ activities: [], pending_candidates: [] }))
    }
    const dailyJobMatch = url.match(/^\/timeline\/daily\/jobs\/([^/]+)$/)
    if (dailyJobMatch) {
      return Promise.resolve(handlers.jobStatus
        ? handlers.jobStatus(dailyJobMatch[1])
        : response({
          job_id: dailyJobMatch[1], status: 'running', progress: { processed: 0, total: 1 },
        }))
    }
    const dailySessionMatch = url.match(/^\/timeline\/daily\/sessions\/([^/]+)$/)
    if (dailySessionMatch) {
      return Promise.resolve(handlers.get
        ? handlers.get(dailySessionMatch[1])
        : response(dailyRtspResult(dailySessionMatch[1])))
    }
    const stopMatch = url.match(/^\/timeline\/sessions\/([^/]+)\/stop$/)
    if (stopMatch && options.method === 'POST') {
      return Promise.resolve(handlers.stop
        ? handlers.stop(stopMatch[1], JSON.parse(options.body))
        : response({ id: stopMatch[1], status: 'completed', rtsp_status: null }))
    }
    const finishMatch = url.match(/^\/timeline\/sessions\/([^/]+)\/finish$/)
    if (finishMatch && options.method === 'POST') {
      return Promise.resolve(handlers.finish
        ? handlers.finish(finishMatch[1])
        : response({ id: finishMatch[1], status: 'completed' }))
    }
    return Promise.resolve(response({ detail: `测试未处理的请求：${url}` }, false, 500))
  })
  vi.stubGlobal('fetch', fetchMock)
  return { calls, fetchMock }
}

function findDailyButton(root, text) {
  return Array.from(root.querySelectorAll('button'))
    .find((button) => button.textContent.trim() === text)
}

function clickDailyButton(root, text) {
  const button = findDailyButton(root, text)
  expect(button, `找不到按钮：${text}`).toBeTruthy()
  expect(button.disabled, `按钮不可用：${text}`).toBe(false)
  button.click()
  return button
}

async function flushDailyRtsp() {
  for (let index = 0; index < 5; index += 1) {
    await Promise.resolve()
    await nextTick()
  }
  await vi.advanceTimersByTimeAsync(0)
}

describe('DailyActivityPage · RTSP 摄像头', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  it('模式切换渲染 RTSP 源摘要、行为 chips 与配置弹窗', async () => {
    mockDailyRtspFetch()
    const wrapper = mount(DailyActivityPage)
    await flushDailyRtsp()
    clickDailyButton(wrapper.element, 'RTSP 摄像头')
    await flushDailyRtsp()

    const panel = wrapper.element.querySelector('.daily-rtsp-controls')
    expect(panel).not.toBeNull()
    expect(panel.textContent).toContain('rtsp://192.0.2.10:554/live')
    expect(panel.textContent).toContain('ad***in')
    expect(panel.textContent).toContain('密码已设置')
    expect(wrapper.element.querySelector('.daily-behavior-chips-label').textContent).toBe('将要检测的行为')
    expect(wrapper.element.querySelectorAll('.daily-behavior-chip')).toHaveLength(8)
    expect(findDailyButton(panel, '开始检测')).toBeTruthy()

    clickDailyButton(panel, '配置')
    await flushDailyRtsp()
    const dialog = wrapper.element.querySelector('[role="dialog"]')
    expect(dialog).not.toBeNull()
    expect(dialog.textContent).toContain('RTSP 摄像头配置')
    expect(document.activeElement.id).toBe('rtsp-source-url')
    clickDailyButton(dialog, '取消')
    await flushDailyRtsp()
    expect(wrapper.element.querySelector('[role="dialog"]')).toBeNull()
    wrapper.unmount()
  })

  it('0 个或超过 8 个启用行为时提示既有文案并禁用 RTSP 开始按钮', async () => {
    const scenarios = [
      { behaviors: [], message: '暂无启用中的行为，请到行为管理启用后再检测' },
      {
        behaviors: [...dailyBehaviors(), { id: 'b9', name: '第九个行为', enabled: true }],
        message: '启用中的行为超过 8 个（9 个），请到行为管理精简后再检测',
      },
    ]
    for (const scenario of scenarios) {
      const { calls } = mockDailyRtspFetch({ behaviors: () => scenario.behaviors })
      const wrapper = mount(DailyActivityPage)
      await flushDailyRtsp()
      clickDailyButton(wrapper.element, 'RTSP 摄像头')
      await flushDailyRtsp()

      expect(wrapper.element.querySelector('.daily-behavior-limit-warning').textContent).toContain(scenario.message)
      expect(findDailyButton(wrapper.element.querySelector('.daily-rtsp-controls'), '开始检测').disabled).toBe(true)
      expect(calls.some(([url]) => url === '/timeline/daily/rtsp')).toBe(false)
      wrapper.unmount()
    }
  })

  it('RTSP 启动前复查最新行为列表，0 个或超过 8 个时不创建会话', async () => {
    const scenarios = [
      { behaviors: [], message: '暂无启用中的行为，请到行为管理启用后再检测' },
      {
        behaviors: [...dailyBehaviors(), { id: 'b9', name: '第九个行为', enabled: true }],
        message: '启用中的行为超过 8 个（9 个），请到行为管理精简后再检测',
      },
    ]
    for (const scenario of scenarios) {
      let behaviorCalls = 0
      const { calls } = mockDailyRtspFetch({
        behaviors: () => {
          behaviorCalls += 1
          return behaviorCalls === 1 ? dailyBehaviors() : scenario.behaviors
        },
      })
      const wrapper = mount(DailyActivityPage)
      await flushDailyRtsp()
      clickDailyButton(wrapper.element, 'RTSP 摄像头')
      await flushDailyRtsp()
      clickDailyButton(wrapper.element.querySelector('.daily-rtsp-controls'), '开始检测')
      await flushDailyRtsp()

      expect(wrapper.element.querySelector('.daily-error').textContent).toContain(scenario.message)
      expect(calls.some(([url]) => url === '/timeline/daily/rtsp')).toBe(false)
      wrapper.unmount()
    }
  })

  it('启动提交全部启用行为与全天 RTSP 会话参数', async () => {
    const { calls } = mockDailyRtspFetch()
    const getUserMedia = vi.fn()
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } })
    const wrapper = mount(DailyActivityPage)
    await flushDailyRtsp()
    clickDailyButton(wrapper.element, 'RTSP 摄像头')
    await flushDailyRtsp()
    clickDailyButton(wrapper.element.querySelector('.daily-rtsp-controls'), '开始检测')
    await flushDailyRtsp()

    const startCall = calls.find(([url]) => url === '/timeline/daily/rtsp')
    expect(startCall).toBeTruthy()
    expect(startCall[1].method).toBe('POST')
    expect(JSON.parse(startCall[1].body)).toEqual({
      behavior_ids: dailyBehaviors().map((item) => item.id),
      segment: 15,
      fps: 1,
      workers: 1,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai',
    })
    expect(wrapper.element.querySelector('.daily-behavior-chips-label').textContent).toBe('检测的行为')
    expect(wrapper.element.querySelector('.daily-rtsp-status').textContent).toBe('运行中')
    expect(getUserMedia).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('运行中轮询渲染摘要、未知区间并保留候选采纳与忽略决定', async () => {
    const summary = dailyRtspResult('daily-rtsp-1', 'running', {
      activities: [{
        event_id: 'activity-1', activity: '看书', start: '09:00', end: '09:05',
        start_offset: 0, end_offset: 300, confidence: 'high', evidence: '正在翻书',
      }],
      pending_candidates: [
        { event_id: 'candidate-adopt', activity: '打电话', start: '09:06', end: '09:07', start_offset: 360 },
        { event_id: 'candidate-ignore', activity: '签收快递', start: '09:08', end: '09:09', start_offset: 480 },
      ],
      unknown_intervals: [{
        window_id: 'unknown-1', start_offset: 600, end_offset: 615,
        error_detail: 'RTSP 断流，窗口未分析',
      }],
    })
    const { calls } = mockDailyRtspFetch({ get: () => response(summary) })
    const wrapper = mount(DailyActivityPage)
    await flushDailyRtsp()
    clickDailyButton(wrapper.element, 'RTSP 摄像头')
    await flushDailyRtsp()
    clickDailyButton(wrapper.element.querySelector('.daily-rtsp-controls'), '开始检测')
    await flushDailyRtsp()
    await vi.advanceTimersByTimeAsync(2000)
    await flushDailyRtsp()

    expect(wrapper.element.querySelector('.daily-activities').textContent).toContain('正在翻书')
    expect(wrapper.element.querySelector('.daily-activities').textContent).toContain('RTSP 断流，窗口未分析')
    expect(wrapper.element.querySelector('.daily-activities').textContent).not.toContain('未检出')
    expect(wrapper.element.querySelectorAll('.candidate-item')).toHaveLength(2)
    const adoptItem = [...wrapper.element.querySelectorAll('.candidate-item')]
      .find((item) => item.textContent.includes('打电话'))
    const ignoreItem = [...wrapper.element.querySelectorAll('.candidate-item')]
      .find((item) => item.textContent.includes('签收快递'))
    clickDailyButton(adoptItem, '采纳')
    clickDailyButton(ignoreItem, '忽略')
    await flushDailyRtsp()
    expect(wrapper.element.querySelectorAll('.candidate-item')).toHaveLength(0)
    expect(wrapper.element.querySelector('.daily-activities').textContent).toContain('打电话')
    expect(wrapper.element.querySelector('.daily-activities').textContent).not.toContain('签收快递')

    await vi.advanceTimersByTimeAsync(2000)
    await flushDailyRtsp()
    expect(calls.filter(([url]) => url === '/timeline/daily/sessions/daily-rtsp-1').length).toBeGreaterThanOrEqual(2)
    expect(wrapper.element.querySelectorAll('.candidate-item')).toHaveLength(0)
    expect(wrapper.element.querySelector('.daily-activities').textContent).toContain('打电话')
    expect(wrapper.element.querySelector('.daily-activities').textContent).not.toContain('签收快递')
    wrapper.unmount()
  })

  it('停止只调用一次服务端编排且不调用 finish，新会话清空候选决定', async () => {
    let status = 'running'
    const stopDeferred = dailyRtspDeferred()
    const candidate = {
      event_id: 'candidate-restart', activity: '打电话', start: '09:06', end: '09:07', start_offset: 360,
    }
    const summary = () => dailyRtspResult('daily-rtsp-1', status, {
      activities: [], pending_candidates: [candidate], unknown_intervals: [], evidence: [],
    })
    const { calls } = mockDailyRtspFetch({
      start: () => response(summary(), true, 201),
      get: () => response(summary()),
      stop: (id, body) => {
        expect(id).toBe('daily-rtsp-1')
        expect(body).toEqual({})
        return stopDeferred.promise
      },
    })
    const wrapper = mount(DailyActivityPage)
    await flushDailyRtsp()
    clickDailyButton(wrapper.element, 'RTSP 摄像头')
    await flushDailyRtsp()
    clickDailyButton(wrapper.element.querySelector('.daily-rtsp-controls'), '开始检测')
    await flushDailyRtsp()
    clickDailyButton(wrapper.element.querySelector('.candidate-item'), '采纳')
    await flushDailyRtsp()
    expect(wrapper.element.querySelectorAll('.candidate-item')).toHaveLength(0)

    clickDailyButton(wrapper.element.querySelector('.daily-rtsp-controls'), '停止')
    await flushDailyRtsp()
    const stopping = findDailyButton(wrapper.element.querySelector('.daily-rtsp-controls'), '停止中…')
    expect(stopping).toBeTruthy()
    expect(stopping.disabled).toBe(true)
    expect(calls.filter(([url]) => url === '/timeline/sessions/daily-rtsp-1/stop')).toHaveLength(1)

    status = 'completed'
    stopDeferred.resolve(response({ id: 'daily-rtsp-1', status: 'completed', rtsp_status: null }))
    await flushDailyRtsp()
    expect(wrapper.element.querySelector('.daily-rtsp-status').textContent).toBe('已停止')
    expect(calls.some(([url]) => url.endsWith('/finish'))).toBe(false)

    clickDailyButton(wrapper.element.querySelector('.daily-rtsp-controls'), '开始检测')
    await flushDailyRtsp()
    expect(calls.filter(([url]) => url === '/timeline/daily/rtsp')).toHaveLength(2)
    expect(wrapper.element.querySelectorAll('.candidate-item')).toHaveLength(1)
    expect(wrapper.element.querySelector('.daily-activities').textContent).not.toContain('打电话')
    wrapper.unmount()
  })

  it('挂载时发现 running 全天 RTSP 会话自动挂载并渲染摘要', async () => {
    const { calls } = mockDailyRtspFetch({
      list: () => response({
        total: 1, page: 1, page_size: 20,
        items: [{ id: 'daily-rtsp-existing', status: 'running', source: 'daily_rtsp_camera', rtsp_status: 'running' }],
      }),
      get: (id) => response(dailyRtspResult(id, 'running', {
        activities: [{ event_id: 'restored', activity: '恢复的活动', start_offset: 0, start: '08:00', end: '08:05' }],
      })),
    })
    const wrapper = mount(DailyActivityPage)
    await flushDailyRtsp()
    await vi.advanceTimersByTimeAsync(2000)
    await flushDailyRtsp()

    expect(wrapper.element.querySelector('.daily-mode-switch button:last-child').getAttribute('aria-pressed')).toBe('true')
    expect(wrapper.element.querySelector('.daily-rtsp-status').textContent).toBe('运行中')
    expect(wrapper.element.querySelector('.daily-activities').textContent).toContain('恢复的活动')
    expect(wrapper.element.querySelector('.daily-behavior-chips-label').textContent).toBe('检测的行为')
    expect(calls.some(([url]) => url.includes('source=daily_rtsp_camera'))).toBe(true)
    expect(calls.some(([url]) => url === '/timeline/daily/rtsp')).toBe(false)
    wrapper.unmount()
  })

  it('挂载列表滞后返回不得抢占进行中的浏览器摄像头会话', async () => {
    mockDailyCameraMedia()
    const listDeferred = dailyRtspDeferred()
    const { calls } = mockDailyRtspFetch({
      list: () => listDeferred.promise,
      get: (id) => response(dailyRtspResult(id, id === 'session-camera-1' ? 'completed' : 'running')),
    })
    const wrapper = mount(DailyActivityPage)
    await flushDailyRtsp()
    clickDailyButton(wrapper.element, '本机摄像头')
    await flushDailyRtsp()
    primeCameraPreview(wrapper)
    clickDailyButton(wrapper.element.querySelector('.daily-camera-actions'), '开始检测')
    await flushDailyRtsp()
    expect(wrapper.element.querySelector('.daily-camera-status')).not.toBeNull()

    listDeferred.resolve(response({
      total: 1, page: 1, page_size: 20,
      items: [{ id: 'daily-rtsp-late', status: 'running', source: 'daily_rtsp_camera', rtsp_status: 'running' }],
    }))
    await flushDailyRtsp()
    const [, cameraMode, rtspMode] = wrapper.element.querySelectorAll('.daily-mode-switch button')
    expect(cameraMode.getAttribute('aria-pressed')).toBe('true')
    expect(rtspMode.getAttribute('aria-pressed')).toBe('false')
    expect(wrapper.element.querySelector('.daily-rtsp-controls')).toBeNull()
    expect(wrapper.element.querySelector('.daily-camera-status')).not.toBeNull()
    await vi.advanceTimersByTimeAsync(2000)
    await flushDailyRtsp()
    expect(calls.some(([url]) => url === '/timeline/daily/sessions/daily-rtsp-late')).toBe(false)

    clickDailyButton(wrapper.element.querySelector('.daily-camera-actions'), '停止')
    await flushDailyRtsp()
    expect(calls.some(([url]) => url === '/timeline/sessions/session-camera-1/stop')).toBe(true)
    expect(calls.some(([url]) => url === '/timeline/sessions/session-camera-1/finish')).toBe(true)
    expect(calls.some(([url]) => url === '/timeline/sessions/daily-rtsp-late/stop')).toBe(false)
    wrapper.unmount()
  })

  it('挂载列表滞后返回不得抢占在途上传任务', async () => {
    const listDeferred = dailyRtspDeferred()
    const { calls } = mockDailyRtspFetch({ list: () => listDeferred.promise })
    const wrapper = mount(DailyActivityPage)
    await flushDailyRtsp()
    const input = wrapper.element.querySelector('input[type="file"]')
    Object.defineProperty(input, 'files', {
      value: [new File(['video'], 'day.mp4', { type: 'video/mp4' })], configurable: true,
    })
    input.dispatchEvent(new Event('change', { bubbles: true }))
    await flushDailyRtsp()
    wrapper.element.querySelector('.daily-controls > button').click()
    await flushDailyRtsp()
    expect(wrapper.element.querySelector('.daily-job-id').textContent).toContain('job-upload')

    listDeferred.resolve(response({
      total: 1, page: 1, page_size: 20,
      items: [{ id: 'daily-rtsp-late', status: 'running', source: 'daily_rtsp_camera', rtsp_status: 'running' }],
    }))
    await flushDailyRtsp()
    const [uploadMode, , rtspMode] = wrapper.element.querySelectorAll('.daily-mode-switch button')
    expect(uploadMode.getAttribute('aria-pressed')).toBe('true')
    expect(rtspMode.getAttribute('aria-pressed')).toBe('false')
    expect(wrapper.element.querySelector('.daily-job-id').textContent).toContain('job-upload')
    await vi.advanceTimersByTimeAsync(2000)
    await flushDailyRtsp()
    expect(calls.some(([url]) => url === '/timeline/daily/jobs/job-upload')).toBe(true)
    expect(calls.some(([url]) => url === '/timeline/daily/sessions/daily-rtsp-late')).toBe(false)
    expect(calls.some(([url]) => url === '/timeline/daily/rtsp')).toBe(false)
    wrapper.unmount()
  })

  it('恢复在途上传任务期间 RTSP 列表先到也不得抢占并中断任务轮询', async () => {
    localStorage.setItem(LAST_JOB_KEY, 'job-restore-running')
    const resultDeferred = dailyRtspDeferred()
    const { calls } = mockDailyRtspFetch({
      jobResult: () => resultDeferred.promise,
      jobStatus: (id) => response({
        job_id: id, status: 'running', progress: { processed: 1, total: 4 },
      }),
      list: () => response({
        total: 1, page: 1, page_size: 20,
        items: [{ id: 'daily-rtsp-restore-race', status: 'running', source: 'daily_rtsp_camera', rtsp_status: 'running' }],
      }),
    })
    const wrapper = mount(DailyActivityPage)
    await flushDailyRtsp()

    // 旧任务结果仍在途时 RTSP 列表已经可用；结果随后按未完成拒绝，必须进入任务轮询。
    resultDeferred.resolve(response({ detail: '任务尚未完成' }, false, 409))
    await flushDailyRtsp()
    await vi.advanceTimersByTimeAsync(2000)
    await flushDailyRtsp()

    const [uploadMode, , rtspMode] = wrapper.element.querySelectorAll('.daily-mode-switch button')
    expect(uploadMode.getAttribute('aria-pressed')).toBe('true')
    expect(rtspMode.getAttribute('aria-pressed')).toBe('false')
    expect(wrapper.element.querySelector('.daily-job-id').textContent).toContain('job-restore-running')
    expect(calls.some(([url]) => url === '/timeline/daily/jobs/job-restore-running')).toBe(true)
    expect(calls.some(([url]) => url === '/timeline/daily/sessions/daily-rtsp-restore-race')).toBe(false)
    wrapper.unmount()
  })

  it('全天 RTSP 启动响应晚于页面卸载时仍保留服务端会话', async () => {
    const startCall = dailyRtspDeferred()
    const { calls } = mockDailyRtspFetch({ start: () => startCall.promise })
    const wrapper = mount(DailyActivityPage)
    await flushDailyRtsp()
    clickDailyButton(wrapper.element, 'RTSP 摄像头')
    await flushDailyRtsp()
    clickDailyButton(wrapper.element.querySelector('.daily-rtsp-controls'), '开始检测')
    await flushDailyRtsp()
    wrapper.unmount()
    startCall.resolve(response(dailyRtspResult('daily-rtsp-late', 'running'), true, 201))
    await flushDailyRtsp()
    expect(calls.some(([url]) => url === '/timeline/sessions/daily-rtsp-late/stop')).toBe(false)
  })
})
