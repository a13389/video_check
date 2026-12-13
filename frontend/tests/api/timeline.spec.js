import {
  getDailyCameraSession,
  getDailyJob,
  getDailyJobResult,
  getRtspSource,
  listTimelineSessions,
  startRtspDailySession,
  startRtspSession,
  stopTimelineSession,
  submitDailyCameraWindow,
  submitDailyDetect,
  testRtspSource,
  updateRtspSource,
} from '../../src/api/timeline.js'

it('submits offline daily detection', async () => {
  global.fetch = vi.fn().mockResolvedValueOnce({
    ok: true,
    json: async () => ({ job_id: 'j1', status: 'queued' }),
  })
  const result = await submitDailyDetect({
    video: new File(['video'], 'test.mp4'),
    recordingStartedAt: '2026-12-08T08:00:00+08:00',
    timezone: 'Asia/Shanghai',
    sessionLabel: '白天',
    workers: 2,
  })
  expect(result.job_id).toBe('j1')
  expect(fetch).toHaveBeenCalledWith('/timeline/daily/detect', expect.objectContaining({ method: 'POST' }))
  const body = fetch.mock.calls[0][1].body
  expect(body).toBeInstanceOf(FormData)
  expect(body.get('video').name).toBe('test.mp4')
  expect(body.get('recording_started_at')).toBe('2026-12-08T08:00:00+08:00')
  expect(body.get('timezone')).toBe('Asia/Shanghai')
  expect(body.get('session_label')).toBe('白天')
  expect(body.get('workers')).toBe('2')
})

it('fetches daily job status and result', async () => {
  global.fetch = vi.fn()
    .mockResolvedValueOnce({
      ok: true,
      json: async () => ({ job_id: 'j1', status: 'running', progress: { processed: 1, total: 3 } }),
    })
    .mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        session_id: 's1', timezone: 'Asia/Shanghai',
        activities: [], pending_candidates: [], unknown_intervals: [],
      }),
    })
  const status = await getDailyJob('j1')
  expect(status.progress.total).toBe(3)
  expect(fetch).toHaveBeenCalledWith('/timeline/daily/jobs/j1', {})
  const result = await getDailyJobResult('j1')
  expect(result.session_id).toBe('s1')
  expect(fetch).toHaveBeenCalledWith('/timeline/daily/jobs/j1/result', {})
})

it('refreshes a daily camera session after skipped or finish', async () => {
  global.fetch = vi.fn().mockResolvedValueOnce({
    ok: true,
    json: async () => ({ id: 's1', unknown_intervals: [{}], next_window: { segment_seconds: 5, fps: 1 } }),
  })
  const result = await getDailyCameraSession('s1')
  expect(result.unknown_intervals).toHaveLength(1)
  expect(fetch).toHaveBeenCalledWith('/timeline/daily/sessions/s1', {})
})

it('submits daily camera window and returns next_window', async () => {
  global.fetch = vi.fn().mockResolvedValueOnce({
    ok: true,
    json: async () => ({ id: 's1', next_window: { segment_seconds: 30, fps: 0.5 } }),
  })
  const result = await submitDailyCameraWindow('s1', {
    id: 'w1', start: 0, end: 5, frames: [{ blob: new Blob(['frame']), offset: 0 }],
  })
  expect(result.next_window.segment_seconds).toBe(30)
  expect(fetch).toHaveBeenCalledWith('/timeline/daily/camera/segment', expect.objectContaining({ method: 'POST' }))
  const body = fetch.mock.calls[0][1].body
  expect(body).toBeInstanceOf(FormData)
  expect(body.get('session_id')).toBe('s1')
  expect(body.get('window_id')).toBe('w1')
  expect(body.get('frame_offsets')).toBe('[0]')
})

it('读取并保存 RTSP 源，探测连通性', async () => {
  global.fetch = vi.fn()
    .mockResolvedValueOnce({ ok: true, json: async () => ({ configured: false, url: '' }) })
    .mockResolvedValueOnce({
      ok: true,
      json: async () => ({ configured: true, url: 'rtsp://h/1', username_masked: 'a***', has_password: true, password_masked: '********' }),
    })
    .mockResolvedValueOnce({ ok: true, json: async () => ({ ok: true, message: '首帧 0.3 秒' }) })
  const source = await getRtspSource()
  expect(source.configured).toBe(false)
  expect(fetch).toHaveBeenNthCalledWith(1, '/timeline/rtsp/source', {})
  const payload = { url: 'rtsp://h/1', username: 'admin', password: 'pw', note: '客厅' }
  const updated = await updateRtspSource(payload)
  expect(updated.username_masked).toBe('a***')
  const [updateUrl, updateOptions] = fetch.mock.calls[1]
  expect(updateUrl).toBe('/timeline/rtsp/source')
  expect(updateOptions.method).toBe('PUT')
  expect(JSON.parse(updateOptions.body)).toEqual(payload)
  const probe = await testRtspSource()
  expect(probe).toEqual({ ok: true, message: '首帧 0.3 秒' })
  expect(fetch).toHaveBeenNthCalledWith(3, '/timeline/rtsp/source/test', { method: 'POST' })
})

it('启动家庭与全天 RTSP 会话', async () => {
  global.fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ session_id: 's1', status: 'running' }) })
  const family = await startRtspSession({
    behavior_ids: ['b1'], segment: 15, fps: 1, workers: 4, timezone: 'Asia/Shanghai',
  })
  expect(family.session_id).toBe('s1')
  const daily = await startRtspDailySession({
    behavior_ids: ['b1'], segment: 30, fps: 0.5, workers: 2, timezone: 'Asia/Shanghai',
  })
  expect(daily.status).toBe('running')
  const [familyUrl, familyOptions] = fetch.mock.calls[0]
  expect(familyUrl).toBe('/timeline/sessions/rtsp')
  expect(familyOptions.method).toBe('POST')
  expect(JSON.parse(familyOptions.body)).toEqual({
    behavior_ids: ['b1'], segment: 15, fps: 1, workers: 4, timezone: 'Asia/Shanghai',
  })
  const [dailyUrl, dailyOptions] = fetch.mock.calls[1]
  expect(dailyUrl).toBe('/timeline/daily/rtsp')
  expect(JSON.parse(dailyOptions.body)).toEqual({
    behavior_ids: ['b1'], segment: 30, fps: 0.5, workers: 2, timezone: 'Asia/Shanghai',
  })
})

it('停止会话缺省偏移时不放 body 字段，浏览器会话保留偏移', async () => {
  global.fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ id: 's1', status: 'completed' }) })
  await stopTimelineSession('s1')
  expect(fetch.mock.calls[0][0]).toBe('/timeline/sessions/s1/stop')
  expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({})
  await stopTimelineSession('s1', 3, 5)
  expect(fetch.mock.calls[0][0]).toBe('/timeline/sessions/s1/stop')
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({ end_offset: 3, last_allocated_end: 5 })
})

it('会话列表仅在 source 非空时拼接 source 参数', async () => {
  global.fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ items: [] }) })
  await listTimelineSessions({ source: 'rtsp_camera' })
  await listTimelineSessions()
  expect(fetch.mock.calls[0][0]).toContain('source=rtsp_camera')
  expect(fetch.mock.calls[1][0]).not.toContain('source=')
})
