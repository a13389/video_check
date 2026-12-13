import { nextTick } from 'vue'
import CameraDetection from '../src/components/CameraDetection.vue'
import { mount } from './testUtils'

const props = {
  behavior: '有人摔倒',
  segment: 2,
  fps: 2,
  workers: 1,
}

function response(payload, ok = true) {
  return { ok, status: ok ? 200 : 422, json: async () => payload }
}

function segmentReport(start, end, found = false) {
  const segment = {
    start,
    end,
    found,
    confidence: found ? 'high' : 'low',
    evidence: found ? '有人倒地' : '未见目标行为',
  }
  return {
    video: '本机摄像头',
    behavior: '有人摔倒',
    provider: 'dashscope',
    model: 'qwen3-vl-plus',
    total_segments: 1,
    hits: found ? [segment] : [],
    hit_time_ranges: found ? [`${start}-${end}s`] : [],
    all_segments: [segment],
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

async function settle() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
}

describe('CameraDetection', () => {
  let track
  let stream
  let getUserMedia

  beforeEach(() => {
    vi.useFakeTimers()
    track = { stop: vi.fn(), addEventListener: vi.fn() }
    stream = {
      getTracks: vi.fn(() => [track]),
      getVideoTracks: vi.fn(() => [track]),
    }
    getUserMedia = vi.fn().mockResolvedValue(stream)
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } })
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() })
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((callback) => {
      callback(new Blob(['jpeg-frame'], { type: 'image/jpeg' }))
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('仅主动启动时申请无音频权限，停止时释放媒体轨道', async () => {
    const statusSpy = vi.fn()
    const wrapper = mount(CameraDetection, { ...props, onStatusChange: statusSpy })

    expect(getUserMedia).not.toHaveBeenCalled()
    await wrapper.vm.start()
    expect(getUserMedia).toHaveBeenCalledWith({ video: true, audio: false })
    expect(statusSpy).toHaveBeenLastCalledWith(expect.objectContaining({ running: true }))

    await expect(wrapper.vm.stop()).resolves.toBe(true)
    expect(track.stop).toHaveBeenCalledOnce()
    expect(statusSpy).toHaveBeenLastCalledWith(expect.objectContaining({ running: false }))
    wrapper.unmount()
  })

  it('权限被拒绝时给出明确提示且不启动抽帧', async () => {
    const errorSpy = vi.fn()
    getUserMedia.mockRejectedValue(new DOMException('denied', 'NotAllowedError'))
    const wrapper = mount(CameraDetection, { ...props, onError: errorSpy })

    await wrapper.vm.start()

    expect(errorSpy).toHaveBeenCalledWith(expect.stringContaining('摄像头权限被拒绝'))
    expect(wrapper.element.textContent).toContain('等待启动摄像头')
    wrapper.unmount()
  })

  it('按时间窗口上传有序 JPEG，并保留会话时间范围', async () => {
    const reportSpy = vi.fn()
    const fetchMock = vi.fn().mockResolvedValue(response(segmentReport(0, 2)))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(CameraDetection, { ...props, onReport: reportSpy })
    enableVideo(wrapper)

    await wrapper.vm.start()
    await settle()
    await vi.advanceTimersByTimeAsync(2000)
    await settle()

    expect(fetchMock).toHaveBeenCalledOnce()
    const [url, options] = fetchMock.mock.calls[0]
    expect(url).toBe('/detect/camera/segment')
    expect(options.body.get('start')).toBe('0')
    expect(options.body.get('end')).toBe('2')
    expect(options.body.get('behavior')).toBe('有人摔倒')
    expect(options.body.getAll('frames')).toHaveLength(4)
    expect(options.body.getAll('frames')[0].name).toBe('frame_000000001.jpg')
    expect(reportSpy).toHaveBeenLastCalledWith(expect.objectContaining({ total_segments: 1 }))
    wrapper.unmount()
  })

  it('合并多个窗口并仅将布尔 true 计入命中', async () => {
    const reportSpy = vi.fn()
    const fetchMock = vi.fn().mockImplementation(async (_url, options) => {
      const start = Number(options.body.get('start'))
      return response(segmentReport(start, start + 1, start === 1))
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(CameraDetection, {
      ...props,
      segment: 1,
      fps: 1,
      workers: 2,
      onReport: reportSpy,
    })
    enableVideo(wrapper)

    await wrapper.vm.start()
    await vi.advanceTimersByTimeAsync(2000)
    await settle()

    const report = reportSpy.mock.calls.at(-1)[0]
    expect(report.total_segments).toBe(2)
    expect(report.all_segments.map((item) => item.start)).toEqual([0, 1])
    expect(report.hits).toHaveLength(1)
    expect(report.hits[0].start).toBe(1)
    expect(report.hit_time_ranges).toEqual(['1-2s'])
    wrapper.unmount()
  })

  it('并发饱和时跳过窗口并明确标记未分析，不建立无限队列', async () => {
    const reportSpy = vi.fn()
    const statusSpy = vi.fn()
    let resolveRequest
    const fetchMock = vi.fn().mockReturnValue(new Promise((resolve) => {
      resolveRequest = resolve
    }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(CameraDetection, {
      ...props,
      segment: 1,
      fps: 1,
      workers: 1,
      onReport: reportSpy,
      onStatusChange: statusSpy,
    })
    enableVideo(wrapper)

    await wrapper.vm.start()
    await vi.advanceTimersByTimeAsync(2000)
    await settle()

    expect(fetchMock).toHaveBeenCalledOnce()
    const report = reportSpy.mock.calls.at(-1)[0]
    expect(report.total_segments).toBe(1)
    expect(report.hits).toEqual([])
    expect(report.all_segments[0].confidence).toBe('error')
    expect(report.all_segments[0].evidence).toContain('已跳过')
    expect(statusSpy).toHaveBeenLastCalledWith(expect.objectContaining({ pending: 1, skipped: 1 }))

    wrapper.unmount()
    resolveRequest?.(response(segmentReport(0, 1)))
    await settle()
  })

  it('停止后的在途请求完成前，直接调用 start 也不会重新打开摄像头', async () => {
    const segmentResolvers = []
    const fetchMock = vi.fn().mockImplementation(() => new Promise((resolve) => { segmentResolvers.push(resolve) }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(CameraDetection, { ...props, segment: 1, fps: 1, workers: 1 })
    enableVideo(wrapper)
    await wrapper.vm.start()
    await vi.advanceTimersByTimeAsync(1000)
    await settle()

    const stopping = wrapper.vm.stop()
    await settle()
    await wrapper.vm.start()
    await settle()
    expect(getUserMedia).toHaveBeenCalledTimes(1)

    segmentResolvers.splice(0).forEach((resolve) => resolve(response(segmentReport(0, 1))))
    await stopping
    await settle()
    wrapper.unmount()
  })

  it('停止时提交已有帧的最后不完整窗口', async () => {
    const fetchMock = vi.fn().mockResolvedValue(response(segmentReport(0, 0.001)))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(CameraDetection, { ...props, segment: 10, fps: 1 })
    enableVideo(wrapper)

    await wrapper.vm.start()
    await settle()
    wrapper.vm.stop()
    await settle()

    expect(fetchMock).toHaveBeenCalledOnce()
    const body = fetchMock.mock.calls[0][1].body
    expect(body.get('start')).toBe('0')
    expect(Number(body.get('end'))).toBeGreaterThan(0)
    expect(Number(body.get('end'))).toBeLessThan(10)
    expect(body.getAll('frames')).toHaveLength(1)
    expect(track.stop).toHaveBeenCalledOnce()
    wrapper.unmount()
  })
})
