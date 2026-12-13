import { defineComponent, h, nextTick } from 'vue'
import { useCameraCapture } from '../src/composables/useCameraCapture'
import { mount } from './testUtils'

function makeHarness(options) {
  return defineComponent({
    setup(_, { expose }) {
      const capture = useCameraCapture(options)
      expose({ capture })
      return () => h('div', [h('video', { ref: capture.videoElement })])
    },
  })
}

async function settle() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
}

describe('useCameraCapture', () => {
  let track

  beforeEach(() => {
    vi.useFakeTimers()
    track = { stop: vi.fn(), addEventListener: vi.fn() }
    const stream = {
      getTracks: vi.fn(() => [track]),
      getVideoTracks: vi.fn(() => [track]),
    }
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(stream) } })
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

  it('adjusts next window from onWindowResult', async () => {
    const submitted = []
    const onWindowResult = vi.fn((session, result) => {
      session.segment = result.next_window.segment_seconds
      session.fps = result.next_window.fps
    })
    const Harness = makeHarness({
      getConfig: () => ({ segment: 2, fps: 1, workers: 2 }),
      beforeCapture: async () => ({ id: 'sess-1' }),
      submitWindow: vi.fn(async (payload) => {
        submitted.push(payload)
        return { next_window: { segment_seconds: 4, fps: 0.5 } }
      }),
      recordSkipped: vi.fn(),
      onWindowResult,
    })
    const wrapper = mount(Harness)
    const video = wrapper.element.querySelector('video')
    Object.defineProperties(video, {
      readyState: { value: 2, configurable: true },
      videoWidth: { value: 640, configurable: true },
      videoHeight: { value: 480, configurable: true },
    })
    await wrapper.vm.capture.start()
    await settle()

    await vi.advanceTimersByTimeAsync(2000)
    await settle()
    expect(submitted).toHaveLength(1)
    expect(submitted[0].end).toBe(2)
    expect(onWindowResult).toHaveBeenCalledWith(
      expect.anything(),
      { next_window: { segment_seconds: 4, fps: 0.5 } },
    )

    // fps 降为 0.5 后，t=3 不再抓帧；下一窗口 [2, 4) 只有 t=2 一帧
    await vi.advanceTimersByTimeAsync(1000)
    await settle()
    expect(submitted).toHaveLength(1)

    await vi.advanceTimersByTimeAsync(1000)
    await settle()
    expect(submitted).toHaveLength(2)
    expect(submitted[1].start).toBe(2)
    expect(submitted[1].end).toBe(4)
    expect(submitted[1].frames).toHaveLength(1)

    // segment 升为 4 后，响应之后新分配的窗口为 [4, 8)
    await vi.advanceTimersByTimeAsync(4000)
    await settle()
    expect(submitted).toHaveLength(3)
    expect(submitted[2].start).toBe(4)
    expect(submitted[2].end).toBe(8)
    wrapper.unmount()
  })

  it('routes skipped-window responses through onWindowResult', async () => {
    const onWindowResult = vi.fn((session, result) => {
      session.segment = result.next_window.segment_seconds
    })
    const Harness = makeHarness({
      getConfig: () => ({ segment: 2, fps: 1, workers: 1 }),
      beforeCapture: async () => ({ id: 'sess-1' }),
      recordSkipped: vi.fn(async () => ({ next_window: { segment_seconds: 5, fps: 1 } })),
      onWindowResult,
    })
    const wrapper = mount(Harness)
    await wrapper.vm.capture.start()
    await vi.advanceTimersByTimeAsync(2000)
    await settle()
    expect(onWindowResult).toHaveBeenCalledWith(
      expect.anything(), { next_window: { segment_seconds: 5, fps: 1 } },
    )
    wrapper.unmount()
  })

  it('reports lastAllocatedEnd from the actual allocated window end', async () => {
    const responses = [
      { next_window: { segment_seconds: 8, fps: 1 } },
      { next_window: { segment_seconds: 2, fps: 1 } },
      { next_window: { segment_seconds: 2, fps: 1 } },
    ]
    const stopSession = vi.fn(async () => true)
    const finishSession = vi.fn(async () => true)
    const Harness = makeHarness({
      getConfig: () => ({ segment: 2, fps: 1, workers: 2 }),
      beforeCapture: async () => ({ id: 'sess-1' }),
      submitWindow: vi.fn(async () => responses.shift()),
      recordSkipped: vi.fn(),
      stopSession,
      finishSession,
      onWindowResult: (session, result) => {
        session.segment = result.next_window.segment_seconds
        session.fps = result.next_window.fps
      },
    })
    const wrapper = mount(Harness)
    const video = wrapper.element.querySelector('video')
    Object.defineProperties(video, {
      readyState: { value: 2, configurable: true },
      videoWidth: { value: 640, configurable: true },
      videoHeight: { value: 480, configurable: true },
    })
    await wrapper.vm.capture.start()
    await settle()

    // t=2：窗口 [0,2) 提交，响应把分段升到 8；t=4：窗口 [2,4) 提交，响应把分段降回 2，
    // 响应后新分配的窗口为 [4, 12)。t=7 停止时最后已分配窗口结束时间为 12，
    // lastAllocatedEnd 应为 min(12, 7) = 7，而不是按统一分段推算的 6。
    await vi.advanceTimersByTimeAsync(2000)
    await settle()
    await vi.advanceTimersByTimeAsync(2000)
    await settle()
    await vi.advanceTimersByTimeAsync(3000)
    await settle()

    await wrapper.vm.capture.stop()
    expect(stopSession).toHaveBeenCalledWith(
      expect.anything(),
      { endOffset: 7, lastAllocatedEnd: 7 },
    )
    wrapper.unmount()
  })

  it('抽帧节拍补偿处理耗时，实际帧率贴近配置 fps', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((callback) => {
      setTimeout(() => callback(new Blob(['jpeg-frame'], { type: 'image/jpeg' })), 200)
    })
    const submitted = []
    const Harness = makeHarness({
      getConfig: () => ({ segment: 5, fps: 1, workers: 2 }),
      beforeCapture: async () => ({ id: 'sess-1' }),
      submitWindow: vi.fn(async (payload) => {
        submitted.push(payload)
        return { next_window: { segment_seconds: 5, fps: 1 } }
      }),
      recordSkipped: vi.fn(),
      onWindowResult: () => {},
    })
    const wrapper = mount(Harness)
    const video = wrapper.element.querySelector('video')
    Object.defineProperties(video, {
      readyState: { value: 2, configurable: true },
      videoWidth: { value: 640, configurable: true },
      videoHeight: { value: 480, configurable: true },
    })
    await wrapper.vm.capture.start()
    await vi.advanceTimersByTimeAsync(11000)
    await settle()
    // 每帧抽样耗时 200ms：补偿后 [0,5) 与 [5,10) 各 5 帧；
    // 未补偿时周期被处理耗时拉长，第二窗只剩 4 帧。
    expect(submitted).toHaveLength(2)
    expect(submitted[0].frames).toHaveLength(5)
    expect(submitted[1].frames).toHaveLength(5)
    wrapper.unmount()
  })

  it('零帧尾窗按 no_frames 跳过，不留给收尾补记', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((callback) => callback(null))
    const skipped = []
    const Harness = makeHarness({
      getConfig: () => ({ segment: 2, fps: 1, workers: 1 }),
      beforeCapture: async () => ({ id: 'sess-1' }),
      recordSkipped: vi.fn(async (window, reasonType) => {
        skipped.push({ start: window.start, end: window.end, reasonType })
        return {}
      }),
      stopSession: vi.fn(async () => true),
      finishSession: vi.fn(async () => true),
      onWindowResult: () => {},
    })
    const wrapper = mount(Harness)
    await wrapper.vm.capture.start()
    await vi.advanceTimersByTimeAsync(2000)
    await vi.advanceTimersByTimeAsync(100)
    await wrapper.vm.capture.stop()
    await settle()
    // 中途空窗与零帧尾窗都归为 no_frames；尾窗 end 裁剪到停止时刻，
    // 不留给收尾补记成 missing/not_returned 而错报原因。
    expect(skipped).toHaveLength(2)
    expect(skipped[0]).toMatchObject({ start: 0, end: 2, reasonType: 'no_frames' })
    expect(skipped[1]).toMatchObject({ start: 2, reasonType: 'no_frames' })
    expect(skipped[1].end).toBeCloseTo(2.1)
    wrapper.unmount()
  })
})
