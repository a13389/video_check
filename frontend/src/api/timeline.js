async function request(path, options = {}) {
  const response = await fetch(path, options)
  const payload = response.status === 204 ? null : await response.json().catch(() => null)
  if (!response.ok) {
    const detail = payload?.detail
    const message = typeof detail === 'string'
      ? detail
      : Array.isArray(detail)
        ? `参数校验失败：${detail.map((item) => item.msg).join('；')}`
        : `请求失败（HTTP ${response.status}），请稍后重试。`
    throw new Error(message)
  }
  return payload
}

function jsonOptions(method, payload) {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }
}

export function listBehaviors(includeInactive = false) {
  return request(`/behaviors?include_inactive=${includeInactive}`)
}

export function createBehavior(payload) {
  return request('/behaviors', jsonOptions('POST', payload))
}

export function updateBehavior(id, payload) {
  return request(`/behaviors/${id}`, jsonOptions('PUT', payload))
}

export function copyBehavior(id) {
  return request(`/behaviors/${id}/copy`, { method: 'POST' })
}

export function disableBehavior(id) {
  return request(`/behaviors/${id}/disable`, { method: 'POST' })
}

export function enableBehavior(id) {
  return request(`/behaviors/${id}/enable`, { method: 'POST' })
}

export function deleteBehavior(id) {
  return request(`/behaviors/${id}`, { method: 'DELETE' })
}

export function createTimelineSession(payload) {
  return request('/timeline/sessions', jsonOptions('POST', payload))
}

export function submitTimelineWindow(sessionId, window, { signal } = {}) {
  const body = new FormData()
  body.append('window_id', window.id)
  body.append('start', String(window.start))
  body.append('end', String(window.end))
  body.append('frame_offsets', JSON.stringify(window.frames.map((frame) => frame.offset)))
  window.frames.forEach((frame, index) => {
    body.append('frames', frame.blob, `frame_${String(index + 1).padStart(9, '0')}.jpg`)
  })
  return request(`/timeline/sessions/${sessionId}/segments`, { method: 'POST', body, signal })
}

export function recordSkippedWindow(sessionId, window, reasonType, reason) {
  return request(`/timeline/sessions/${sessionId}/skipped`, jsonOptions('POST', {
    window_id: window.id, start: window.start, end: window.end,
    reason_type: reasonType, reason,
  }))
}

export function sendHeartbeat(sessionId, lastAllocatedEnd, capturedCount) {
  return request(`/timeline/sessions/${sessionId}/heartbeat`, jsonOptions('POST', {
    last_allocated_end: lastAllocatedEnd, captured_count: capturedCount,
  }))
}

// endOffset / lastAllocatedEnd 缺省时不放入 body：RTSP 会话忽略偏移，浏览器会话仍需同时提供两者。
export function stopTimelineSession(sessionId, endOffset = undefined, lastAllocatedEnd = undefined) {
  const payload = {}
  if (endOffset !== undefined) payload.end_offset = endOffset
  if (lastAllocatedEnd !== undefined) payload.last_allocated_end = lastAllocatedEnd
  return request(`/timeline/sessions/${sessionId}/stop`, jsonOptions('POST', payload))
}

export function finishTimelineSession(sessionId) {
  return request(`/timeline/sessions/${sessionId}/finish`, { method: 'POST' })
}

export function getTimelineSession(sessionId) {
  return request(`/timeline/sessions/${sessionId}`)
}

export function listTimelineSessions({ date = '', page = 1, pageSize = 20, timezone = 'Asia/Shanghai', source = '' } = {}) {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize), timezone })
  if (date) params.set('date', date)
  if (source) params.set('source', source)
  return request(`/timeline/sessions?${params}`)
}

export function getDailySummary(date, timezone) {
  return request(`/timeline/daily?${new URLSearchParams({ date, timezone })}`)
}

export function exportTimelineSession(sessionId, format) {
  return `/timeline/sessions/${sessionId}/export?format=${format}`
}

export function deleteTimelineEvent(eventId) {
  return request(`/timeline/events/${eventId}`, { method: 'DELETE' })
}

export function deleteTimelineSession(sessionId) {
  return request(`/timeline/sessions/${sessionId}`, { method: 'DELETE' })
}

export function deleteAllTimelineSessions() {
  return request('/timeline/sessions?confirm=delete_all', { method: 'DELETE' })
}

export function getTimelinePreferences() {
  return request('/timeline/preferences')
}

export function updateTimelinePreferences(payload) {
  return request('/timeline/preferences', jsonOptions('PUT', payload))
}

export function submitDailyDetect({
  video,
  recordingStartedAt = '',
  timezone = 'Asia/Shanghai',
  sessionLabel = '',
  workers = 4,
} = {}) {
  const body = new FormData()
  body.append('video', video)
  if (recordingStartedAt) body.append('recording_started_at', recordingStartedAt)
  body.append('timezone', timezone)
  if (sessionLabel) body.append('session_label', sessionLabel)
  body.append('workers', String(workers))
  return request('/timeline/daily/detect', { method: 'POST', body })
}

export function getDailyJob(jobId) {
  return request(`/timeline/daily/jobs/${jobId}`)
}

export function getDailyJobResult(jobId) {
  return request(`/timeline/daily/jobs/${jobId}/result`)
}

export function getDailyCameraSession(sessionId) {
  return request(`/timeline/daily/sessions/${sessionId}`)
}

export function submitDailyCameraWindow(sessionId, window, { signal } = {}) {
  const body = new FormData()
  body.append('session_id', sessionId)
  body.append('window_id', window.id)
  body.append('start', String(window.start))
  body.append('end', String(window.end))
  body.append('frame_offsets', JSON.stringify(window.frames.map((frame) => frame.offset)))
  window.frames.forEach((frame, index) => {
    body.append('frames', frame.blob, `frame_${String(index + 1).padStart(9, '0')}.jpg`)
  })
  return request('/timeline/daily/camera/segment', { method: 'POST', body, signal })
}

export function getRtspSource() {
  return request('/timeline/rtsp/source')
}

export function updateRtspSource(payload) {
  return request('/timeline/rtsp/source', jsonOptions('PUT', payload))
}

export function testRtspSource() {
  return request('/timeline/rtsp/source/test', { method: 'POST' })
}

export function startRtspSession(payload) {
  return request('/timeline/sessions/rtsp', jsonOptions('POST', payload))
}

export function startRtspDailySession(payload) {
  return request('/timeline/daily/rtsp', jsonOptions('POST', payload))
}
