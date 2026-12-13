<script setup>
import { computed, inject, onBeforeUnmount, reactive, ref, watch } from 'vue'
import {
  createTimelineSession,
  finishTimelineSession,
  getDailyCameraSession,
  getDailyJob,
  getDailyJobResult,
  getRtspSource,
  listBehaviors,
  listTimelineSessions,
  recordSkippedWindow,
  sendHeartbeat,
  startRtspDailySession,
  stopTimelineSession,
  submitDailyCameraWindow,
  submitDailyDetect,
} from '../api/timeline'
import { useCameraCapture } from '../composables/useCameraCapture'
import RtspSourceModal from './RtspSourceModal.vue'

const LAST_JOB_KEY = 'dailyActivity:lastJobId'
const POLL_INTERVAL_MS = 2000
const MAX_POLL_RETRIES = 3
const RTSP_POLL_INTERVAL_MS = 2000
const RTSP_POLL_MAX_RETRIES = 3
const RTSP_SEGMENT_SECONDS = 15
const RTSP_FPS = 1

const emit = defineEmits(['status-change'])

const mode = ref('upload')
const error = ref('')
const loading = ref(false)
const job = ref(null)
const copyFeedback = ref('')
const activities = ref([])
const pendingCandidates = ref([])
const unknownIntervals = ref([])
const evidenceRows = ref([])
const selectedEventId = ref(null)
const selectedFile = ref(null)
const fileInput = ref(null)
const candidateDecisions = new Map()
const sessionLabel = ref('')
const recordingStartedAt = ref('')
const timezone = ref(Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai')
const cameraParams = reactive({ segment: 5, fps: 1, workers: 1 })
const cameraStatus = ref(null)
const cameraBusy = computed(() => Boolean(
  cameraStatus.value?.starting || cameraStatus.value?.running
  || cameraStatus.value?.stopping || cameraStatus.value?.pending > 0
))

// RTSP 会话由服务端采帧和收尾，不经过 useCameraCapture。
const rtspModalOpen = ref(false)
const rtspSource = ref(null)
const rtspSourceError = ref('')
const setModalOpen = inject('setModalOpen', () => {})
watch(rtspModalOpen, (open) => setModalOpen(open), { immediate: true })
const rtsp = reactive({ starting: false, stopping: false, sessionId: null, status: '', rtspStatus: '' })
let rtspStartPromise = null
let rtspStopPromise = null
let rtspSourcePromise = null
let rtspPollTimer = null
let rtspPollGeneration = 0

const rtspBusy = computed(() => (
  rtsp.starting || rtsp.stopping || rtsp.status === 'running' || rtsp.status === 'stopping'
))
const rtspSessionLive = computed(() => (
  rtsp.status === 'running' || rtsp.status === 'stopping' || rtsp.stopping
))
const rtspStopPending = computed(() => rtsp.stopping || rtsp.status === 'stopping')
const rtspStatusText = computed(() => {
  if (rtsp.starting) return '连接中'
  if (rtsp.status === 'completed') return '已停止'
  if (rtsp.status === 'interrupted') return '中断'
  if (rtsp.stopping || rtsp.status === 'stopping' || rtsp.rtspStatus === 'stopping') return '停止中'
  if (rtsp.status === 'running') {
    if (rtsp.rtspStatus === 'connecting') return '连接中'
    if (rtsp.rtspStatus === 'reconnecting') return '重连中'
    return '运行中'
  }
  return '尚未开始'
})
const rtspStateClass = computed(() => {
  const text = rtspStatusText.value
  if (text === '运行中') return 'is-success'
  if (text === '中断') return 'is-danger'
  if (text === '已停止' || text === '尚未开始') return 'is-muted'
  return 'is-warning'
})

watch(
  () => [mode.value, rtsp.starting, rtsp.stopping, rtsp.status, rtsp.rtspStatus],
  () => {
    // App.vue 用同一状态守卫在导航前停止全天会话；RTSP 没有浏览器待传窗口。
    if (mode.value !== 'rtsp') return
    emit('status-change', {
      starting: rtsp.starting,
      running: rtsp.status === 'running',
      stopping: rtsp.stopping || rtsp.status === 'stopping',
      pending: 0, completed: 0, skipped: 0, captured: 0,
      serverManaged: true,
    })
  },
)

const enabledBehaviors = ref([])
const limitBlocked = computed(() => enabledBehaviors.value.length > 8)
const emptyBlocked = computed(() => enabledBehaviors.value.length === 0)
const startBlocked = computed(() => limitBlocked.value || emptyBlocked.value)
const detectionStarted = computed(() => Boolean(job.value) || Boolean(cameraStatus.value)
  || rtsp.starting || Boolean(rtsp.sessionId)
  || activities.value.length > 0 || pendingCandidates.value.length > 0
  || unknownIntervals.value.length > 0)
const chipsLabel = computed(() => (detectionStarted.value ? '检测的行为' : '将要检测的行为'))
const jobStatusLabel = computed(() => ({
  queued: '等待中', running: '检测中', completed: '已完成', failed: '失败',
}[job.value?.status] || '未知状态'))

let pollTimer = null
let pollGeneration = 0
let activeSessionId = null
let heartbeatTimer = null
let disposed = false

function clearHeartbeat() {
  window.clearInterval(heartbeatTimer)
  heartbeatTimer = null
}

const timelineRows = computed(() => {
  const rows = [
    ...activities.value.map((item) => ({ ...item, rowType: 'activity' })),
    ...unknownIntervals.value.map((item) => ({
      ...item,
      rowType: 'unknown',
      activity: '未识别',
      start: item.start || formatSeconds(item.start_offset),
      end: item.end || formatSeconds(item.end_offset),
    })),
  ]
  return rows.sort(compareRows)
})

function rowSortKey(item) {
  if (typeof item.start_offset === 'number') return item.start_offset
  return 0
}

function compareRows(left, right) {
  return rowSortKey(left) - rowSortKey(right)
    || String(left.activity ?? '').localeCompare(String(right.activity ?? ''), 'zh-CN')
}

function formatSeconds(value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return '0'
  return String(Math.round(number * 100) / 100)
}

function eventFrames(eventId) {
  return evidenceRows.value.filter((row) => row.event_id === eventId)
}

function toggleRow(item) {
  if (item.rowType !== 'activity') return
  selectedEventId.value = selectedEventId.value === item.event_id ? null : item.event_id
}

function applyCandidateDecisions(pruneMissing = false) {
  // 只有应用新结果时才按最新候选集清理过期决定。采纳/忽略后的本地过滤
  // 不代表候选已从服务端消失，不能因此清除另一项刚做出的决定。
  const freshItems = new Map(pendingCandidates.value.map((row) => [row.event_id, row]))
  if (pruneMissing) {
    for (const id of [...candidateDecisions.keys()]) {
      if (!freshItems.has(id)) candidateDecisions.delete(id)
    }
  }
  pendingCandidates.value = pendingCandidates.value.filter((row) => !candidateDecisions.has(row.event_id))
  const activityIds = new Set(activities.value.map((row) => row.event_id))
  for (const [id, action] of candidateDecisions) {
    if (action === 'adopted' && !activityIds.has(id)) {
      const candidate = freshItems.get(id)
      if (candidate) {
        activities.value.push(candidate)
        activityIds.add(id)
      }
    }
  }
  activities.value.sort(compareRows)
}

function applyResult(result) {
  activities.value = [...(result.activities ?? [])]
  pendingCandidates.value = [...(result.pending_candidates ?? [])]
  unknownIntervals.value = result.unknown_intervals ?? []
  evidenceRows.value = result.evidence ?? []
  applyCandidateDecisions(true)
  // 已打开详情按事件 ID 从最新结果解析：同 ID 更新时刷新，ID 消失时才关闭。
  if (selectedEventId.value && !activities.value.some((row) => row.event_id === selectedEventId.value)) {
    selectedEventId.value = null
  }
}

function adoptCandidate(item) {
  candidateDecisions.set(item.event_id, 'adopted')
  applyCandidateDecisions()
}

function ignoreCandidate(item) {
  candidateDecisions.set(item.event_id, 'ignored')
  applyCandidateDecisions()
}

async function copyJobId() {
  const jobId = job.value?.job_id
  if (!jobId) return
  try {
    if (!globalThis.navigator?.clipboard?.writeText) throw new Error('clipboard unavailable')
    await globalThis.navigator.clipboard.writeText(jobId)
    if (!disposed && job.value?.job_id === jobId) copyFeedback.value = '已复制任务 ID。'
  } catch {
    if (!disposed && job.value?.job_id === jobId) {
      copyFeedback.value = '复制失败，请手动复制任务 ID。'
    }
  }
}

function friendlyJobError(detail) {
  return String(detail || '全天检测任务失败，请更换视频后重试。').split('\n')[0]
}

function clearPoll() {
  if (pollTimer) {
    window.clearTimeout(pollTimer)
    pollTimer = null
  }
}

function invalidatePolling() {
  pollGeneration += 1
  clearPoll()
  return pollGeneration
}

function isCurrentPoll(jobId, generation) {
  // 轮询有效性只看本组件的代际与卸载状态；共享 localStorage 键会被
  // 其他标签页改写，不能当作停止信号，否则本页轮询会静默卡死。
  return !disposed && generation === pollGeneration
}

function pollJob(jobId, generation, failures = 0, delay = POLL_INTERVAL_MS) {
  if (!isCurrentPoll(jobId, generation)) return
  clearPoll()
  pollTimer = window.setTimeout(async () => {
    pollTimer = null
    if (!isCurrentPoll(jobId, generation)) return
    try {
      const status = await getDailyJob(jobId)
      if (!isCurrentPoll(jobId, generation)) return
      job.value = status
      if (status.status === 'completed') {
        const result = await getDailyJobResult(jobId)
        if (!isCurrentPoll(jobId, generation)) return
        applyResult(result)
        loading.value = false
        error.value = ''
        return
      }
      if (status.status === 'failed') {
        error.value = friendlyJobError(status.error_detail)
        loading.value = false
        return
      }
      error.value = ''
    } catch (err) {
      if (!isCurrentPoll(jobId, generation)) return
      const retry = failures + 1
      if (retry > MAX_POLL_RETRIES) {
        error.value = `${err?.message || '查询任务进度失败。'} 已停止自动重试，请稍后刷新页面。`
        loading.value = false
        return
      }
      error.value = `${err?.message || '查询任务进度失败。'} 将自动重试（${retry}/${MAX_POLL_RETRIES}）。`
      pollJob(jobId, generation, retry, POLL_INTERVAL_MS * 2 ** (retry - 1))
      return
    }
    pollJob(jobId, generation)
  }, delay)
}

async function resumeLastJob() {
  const jobId = localStorage.getItem(LAST_JOB_KEY)
  if (!jobId) return
  const generation = invalidatePolling()
  try {
    const result = await getDailyJobResult(jobId)
    if (!isCurrentPoll(jobId, generation)) return
    applyResult(result)
    job.value = { job_id: jobId, status: 'completed', progress: { processed: 0, total: 0 } }
  } catch {
    if (!isCurrentPoll(jobId, generation)) return
    loading.value = true
    pollJob(jobId, generation)
  }
}

function clearRtspPoll() {
  window.clearTimeout(rtspPollTimer)
  rtspPollTimer = null
}

function invalidateRtspPolling() {
  rtspPollGeneration += 1
  clearRtspPoll()
  return rtspPollGeneration
}

function isCurrentRtspPoll(generation) {
  return !disposed && generation === rtspPollGeneration
}

function applyRtspPayload(payload) {
  if (disposed) return
  rtsp.status = payload.status || ''
  rtsp.rtspStatus = payload.rtsp_status || ''
  // 列表和停止编排返回会话 dict；全天会话查询才带摘要字段。
  if (payload.activities !== undefined || payload.pending_candidates !== undefined
    || payload.unknown_intervals !== undefined) {
    applyResult(payload)
  }
}

function pollRtspSession(sessionId, generation, failures = 0, delay = RTSP_POLL_INTERVAL_MS) {
  // 旧会话和已卸载页面的迟到响应不得覆盖新会话；临时失败仅有界退避。
  if (!isCurrentRtspPoll(generation)) return
  clearRtspPoll()
  rtspPollTimer = window.setTimeout(async () => {
    rtspPollTimer = null
    if (!isCurrentRtspPoll(generation)) return
    try {
      const payload = await getDailyCameraSession(sessionId)
      if (!isCurrentRtspPoll(generation)) return
      applyRtspPayload(payload)
      error.value = ''
      if (payload.status === 'completed' || payload.status === 'interrupted') return
      pollRtspSession(sessionId, generation)
    } catch (err) {
      if (!isCurrentRtspPoll(generation)) return
      const retry = failures + 1
      if (retry > RTSP_POLL_MAX_RETRIES) {
        error.value = `${err?.message || '查询会话进度失败。'} 已停止自动重试，请稍后刷新页面。`
        return
      }
      error.value = `${err?.message || '查询会话进度失败。'} 将自动重试（${retry}/${RTSP_POLL_MAX_RETRIES}）。`
      pollRtspSession(sessionId, generation, retry, RTSP_POLL_INTERVAL_MS * 2 ** (retry - 1))
    }
  }, delay)
}

function ensureRtspSource() {
  if (!rtspSourcePromise) {
    rtspSourcePromise = getRtspSource()
      .then((source) => {
        if (!disposed) rtspSource.value = source
      })
      .catch((err) => {
        if (!disposed) rtspSourceError.value = err?.message || '读取 RTSP 源失败。'
      })
  }
  return rtspSourcePromise
}

function selectMode(nextMode) {
  if (cameraBusy.value || rtspBusy.value || mode.value === nextMode) return
  mode.value = nextMode
  if (nextMode === 'rtsp') ensureRtspSource()
}

function openRtspModal() {
  rtspModalOpen.value = true
}

function onRtspSourceSaved(payload) {
  if (payload && typeof payload === 'object') rtspSource.value = payload
  rtspSourceError.value = ''
}

function attachRtspSession(session, { automatic = false } = {}) {
  if (disposed) return
  const uploadActive = loading.value || ['queued', 'running'].includes(job.value?.status)
  // 挂载列表可能在用户开始上传或浏览器摄像头后才返回，此时不得抢占共享结果。
  if (cameraBusy.value || (automatic && (
    uploadActive || rtsp.starting || rtsp.stopping || rtsp.sessionId
  ))) return
  const sessionId = session.id ?? session.session_id ?? ''
  if (!sessionId) return
  mode.value = 'rtsp'
  ensureRtspSource()
  candidateDecisions.clear()
  // RTSP 会话接管共享结果状态；上传轮询不得再覆盖实时摘要。
  invalidatePolling()
  loading.value = false
  rtsp.sessionId = sessionId
  applyRtspPayload(session)
  const generation = invalidateRtspPolling()
  if (rtsp.status === 'running' || rtsp.status === 'stopping') {
    pollRtspSession(sessionId, generation, 0, automatic ? 0 : RTSP_POLL_INTERVAL_MS)
  }
}

function startRtspFlow() {
  if (rtspBusy.value || startBlocked.value) return rtspStartPromise || Promise.resolve()
  rtspStartPromise = (async () => {
    rtsp.starting = true
    error.value = ''
    try {
      // 与浏览器摄像头一致：创建前复查全部启用行为，挂载后的变化也必须拦截。
      const behaviors = await listBehaviors()
      if (disposed) return
      enabledBehaviors.value = behaviors
      if (!behaviors.length) {
        throw new Error('暂无启用中的行为，请到行为管理启用后再检测')
      }
      if (behaviors.length > 8) {
        throw new Error(`启用中的行为超过 8 个（${behaviors.length} 个），请到行为管理精简后再检测`)
      }
      const created = await startRtspDailySession({
        behavior_ids: behaviors.map((item) => item.id),
        segment: RTSP_SEGMENT_SECONDS,
        fps: RTSP_FPS,
        workers: cameraParams.workers,
        timezone: timezone.value,
      })
      if (disposed) return
      attachRtspSession(created)
    } catch (err) {
      if (!disposed) error.value = err?.message || '启动 RTSP 检测失败。'
    } finally {
      if (!disposed) rtsp.starting = false
      rtspStartPromise = null
    }
  })()
  return rtspStartPromise
}

function stopRtspFlow() {
  if (rtspStopPromise) return rtspStopPromise
  rtspStopPromise = (async () => {
    // 启动请求未决时先等创建结果落地，再停止同一会话。
    if (rtspStartPromise) {
      try {
        await rtspStartPromise
      } catch {
        // 启动失败时没有会话可停。
      }
    }
    if (disposed) return true
    if (rtsp.status === 'completed' || rtsp.status === 'interrupted') return true
    if (!rtsp.sessionId) return true
    const sessionId = rtsp.sessionId
    rtsp.stopping = true
    invalidateRtspPolling()
    try {
      // 单次编排调用：服务端完成 stop → 等待在途分析 → finish，前端不调 finish。
      const final = await stopTimelineSession(sessionId)
      if (disposed) return true
      applyRtspPayload(final)
      try {
        const result = await getDailyCameraSession(sessionId)
        if (!disposed && rtsp.sessionId === sessionId) applyRtspPayload(result)
      } catch (err) {
        if (!disposed) error.value = err?.message || '会话已完成，但刷新最终结果失败。'
      }
      return final.status === 'completed' || final.status === 'interrupted'
    } catch (err) {
      if (disposed) return false
      error.value = err?.message || '停止 RTSP 会话失败。'
      if (rtsp.status === 'running' || rtsp.status === 'stopping') {
        pollRtspSession(sessionId, invalidateRtspPolling())
      }
      return false
    } finally {
      rtsp.stopping = false
    }
  })().finally(() => {
    rtspStopPromise = null
  })
  return rtspStopPromise
}

async function resumeRtspSession() {
  try {
    // 服务端会话不依赖页面存活；重新打开页面时接管仍在运行的全天 RTSP 会话。
    const listing = await listTimelineSessions({ source: 'daily_rtsp_camera' })
    if (disposed) return
    const active = (listing?.items || []).find(
      (item) => item.status === 'running' || item.status === 'stopping',
    )
    if (active) attachRtspSession(active, { automatic: true })
  } catch {
    // 列表读取失败不阻断其他检测方式，刷新页面后可重试。
  }
}

function onFileChange(event) {
  selectedFile.value = event.target.files?.[0] ?? null
}

async function startUpload() {
  if (!selectedFile.value || loading.value) return
  const generation = invalidatePolling()
  error.value = ''
  loading.value = true
  try {
    const created = await submitDailyDetect({
      video: selectedFile.value,
      recordingStartedAt: recordingStartedAt.value
        ? new Date(recordingStartedAt.value).toISOString()
        : '',
      timezone: timezone.value,
      sessionLabel: sessionLabel.value,
      // 与 POST /timeline/daily/detect 默认并发一致；离线多小时视频
      // 串行分析会让任务长时间看似停滞。
      workers: 4,
    })
    if (disposed || generation !== pollGeneration) return
    candidateDecisions.clear()
    job.value = {
      job_id: created.job_id,
      status: created.status,
      progress: { processed: 0, total: 0 },
    }
    localStorage.setItem(LAST_JOB_KEY, created.job_id)
    copyFeedback.value = ''
    pollJob(created.job_id, generation)
  } catch (err) {
    if (disposed || generation !== pollGeneration) return
    error.value = err?.message || '提交检测任务失败。'
    loading.value = false
  }
}

function applyCameraResult(session, result) {
  // 下一窗口建议只作用于当前会话的抽帧节奏；cameraParams 是下一会话的
  // 基础参数，不能被自适应结果上浮，否则“恢复基础参数”会恢复到延长值。
  if (session && result?.next_window) {
    session.segment = result.next_window.segment_seconds
    session.fps = result.next_window.fps
  }
  if (result?.activities) applyResult(result)
}

const capture = useCameraCapture({
  getConfig: () => ({ ...cameraParams }),
  beforeCapture: async ({ signal }) => {
    // 提交行为管理中全部启用行为（不区分内置或自定义）；启动前复查最新
    // 列表，挂载后行为数变化（0 个或超过 8 个）时不创建会话。
    const behaviors = await listBehaviors()
    if (!behaviors.length) {
      throw new Error('暂无启用中的行为，请到行为管理启用后再检测')
    }
    if (behaviors.length > 8) {
      throw new Error(`启用中的行为超过 8 个（${behaviors.length} 个），请到行为管理精简后再检测`)
    }
    const behaviorIds = behaviors.map((item) => item.id)
    const created = await createTimelineSession({
      behavior_ids: behaviorIds,
      segment: cameraParams.segment,
      fps: cameraParams.fps,
      workers: cameraParams.workers,
      timezone: timezone.value,
    })
    candidateDecisions.clear()
    // 摄像头会话接管共享结果状态，停止上传任务轮询，避免两路结果互相覆盖。
    invalidatePolling()
    loading.value = false
    activeSessionId = created.id
    clearHeartbeat()
    if (!signal.aborted && !disposed) {
      heartbeatTimer = window.setInterval(() => {
        if (activeSessionId !== created.id || signal.aborted || disposed) return
        sendHeartbeat(created.id, capture.status.lastAllocatedEnd, capture.status.captured).catch(() => {})
      }, 10000)
    }
    return created
  },
  submitWindow: (window) => submitDailyCameraWindow(window.context.id, {
    id: window.id,
    start: window.start,
    end: window.end,
    frames: window.frames,
  }, { signal: window.signal }),
  recordSkipped: async (window, reasonType, reason) => {
    const recorded = await recordSkippedWindow(window.context.id, window, reasonType, reason)
    try {
      return await getDailyCameraSession(window.context.id)
    } catch (err) {
      error.value = err?.message || '刷新跳过窗口结果失败。'
      return recorded
    }
  },
  stopSession: (context, offsets) => stopTimelineSession(
    context.id, offsets.endOffset, offsets.lastAllocatedEnd,
  ),
  finishSession: async (context) => {
    try {
      const finished = await finishTimelineSession(context.id)
      try {
        applyCameraResult(null, await getDailyCameraSession(context.id))
      } catch (err) {
        error.value = err?.message || '会话已完成，但刷新最终结果失败。'
      }
      return finished
    } finally {
      // 收尾无论成功与否都要停止心跳，避免 finish 失败后计时器泄漏。
      if (activeSessionId === context.id) clearHeartbeat()
    }
  },
  onStatus: (status) => {
    cameraStatus.value = status
    emit('status-change', { ...status })
  },
  onError: (err) => {
    error.value = typeof err === 'string' ? err : err?.message || '摄像头检测出错。'
  },
  onWindowResult: applyCameraResult,
})

const videoElement = capture.videoElement

async function startCamera() {
  error.value = ''
  await capture.start()
}

async function stopCamera() {
  await capture.stop()
}

onBeforeUnmount(() => {
  disposed = true
  clearPoll()
  clearHeartbeat()
  rtspPollGeneration += 1
  clearRtspPoll()
})

async function stop() {
  if (mode.value === 'rtsp') return stopRtspFlow()
  const stopped = await capture.stop()
  if (!capture.status.running) clearHeartbeat()
  return stopped
}

defineExpose({ stop })

async function loadBehaviors() {
  try {
    enabledBehaviors.value = await listBehaviors()
  } catch {
    // 列表加载失败按空处理：禁用开始并提示，避免误用过期集合。
    enabledBehaviors.value = []
  }
}

async function restoreInitialState() {
  // 先确认旧上传任务是否仍在运行，再查询 RTSP 自动挂载；并发恢复会让
  // RTSP 列表抢先使上传恢复代际失效，运行中的任务因此失去轮询。
  await resumeLastJob()
  await resumeRtspSession()
}

loadBehaviors()
restoreInitialState()
</script>

<template>
  <section class="daily-activity-page" aria-labelledby="daily-activity-title">
    <section class="page-intro" aria-labelledby="daily-activity-title">
      <div>
        <p class="eyebrow">DAILY ACTIVITY</p>
        <h1 id="daily-activity-title">全天时间线</h1>
      </div>
      <p>上传视频或使用摄像头，生成全天活动摘要。</p>
    </section>

    <div class="daily-behavior-chips">
      <p class="daily-behavior-chips-label">{{ chipsLabel }}</p>
      <ul class="daily-behavior-chip-list">
        <li v-for="behavior in enabledBehaviors" :key="behavior.id">
          <span class="daily-behavior-chip status-pill">{{ behavior.name }}</span>
        </li>
      </ul>
      <p v-if="limitBlocked" class="daily-behavior-limit-warning" role="alert">
        启用中的行为超过 8 个（{{ enabledBehaviors.length }} 个），请到行为管理精简后再检测
      </p>
      <p v-else-if="emptyBlocked" class="daily-behavior-limit-warning" role="alert">
        暂无启用中的行为，请到行为管理启用后再检测
      </p>
    </div>

    <p v-if="error" class="daily-error" role="alert">{{ error }}</p>

    <section class="panel daily-detection-panel">
      <div class="panel-header">
        <h2>开始检测</h2>
        <div class="daily-mode-switch" role="group" aria-label="检测方式">
          <button
            type="button" class="ui-button ui-button-secondary ui-button-small"
            :class="{ 'is-selected': mode === 'upload' }"
            :aria-pressed="mode === 'upload'"
            :disabled="cameraBusy || rtspBusy"
            @click="selectMode('upload')"
          >
            上传视频
          </button>
          <button
            type="button" class="ui-button ui-button-secondary ui-button-small"
            :class="{ 'is-selected': mode === 'camera' }"
            :aria-pressed="mode === 'camera'"
            :disabled="cameraBusy || rtspBusy"
            @click="selectMode('camera')"
          >
            本机摄像头
          </button>
          <button
            type="button" class="ui-button ui-button-secondary ui-button-small"
            :class="{ 'is-selected': mode === 'rtsp' }"
            :aria-pressed="mode === 'rtsp'"
            :disabled="cameraBusy || rtspBusy"
            @click="selectMode('rtsp')"
          >
            RTSP 摄像头
          </button>
        </div>
      </div>
      <div class="panel-body">
        <div v-if="mode === 'upload'" class="daily-controls">
      <label class="daily-field">
        <span>视频文件</span>
        <input
          ref="fileInput"
          class="visually-hidden"
          type="file"
          accept="video/*"
          tabindex="-1"
          @change="onFileChange"
        />
        <span class="daily-file-row">
          <button type="button" class="ui-button ui-button-secondary" @click="fileInput?.click()">
            {{ selectedFile ? '更换视频' : '选择文件' }}
          </button>
          <span v-if="selectedFile" class="daily-file-name">{{ selectedFile.name }}</span>
        </span>
      </label>
      <label class="daily-field">
        <span>录制开始时间（可选）</span>
        <input v-model="recordingStartedAt" type="datetime-local" />
      </label>
      <label class="daily-field">
        <span>会话标签（可选）</span>
        <input v-model="sessionLabel" type="text" maxlength="100" placeholder="例如：白天" />
      </label>
      <button
        type="button" class="ui-button ui-button-primary"
        :disabled="!selectedFile || loading || startBlocked"
        @click="startUpload"
      >
        {{ loading ? '检测中…' : job?.status === 'failed' ? '重新检测' : '开始检测' }}
      </button>
      <p v-if="job?.status === 'failed' && !selectedFile" class="daily-retry-help">
        原视频不会在服务端保留，请重新选择原视频后再检测。
      </p>
      <div v-if="job" class="daily-job-panel">
        <div class="daily-job-meta">
          <span class="daily-job-id">任务 ID <code>{{ job.job_id }}</code></span>
          <button
            type="button" class="ui-button ui-button-ghost ui-button-small daily-job-copy"
            @click="copyJobId"
          >
            复制任务 ID
          </button>
          <span
            class="status-pill daily-job-status"
            :class="job.status === 'completed' ? 'is-success' : job.status === 'failed' ? 'is-warning' : 'is-muted'"
          >
            {{ jobStatusLabel }}
          </span>
        </div>
        <p v-if="copyFeedback" class="daily-copy-feedback" role="status">{{ copyFeedback }}</p>
        <div v-if="loading || job.status === 'failed'" class="daily-progress" role="status">
          <progress :value="job.progress?.processed ?? 0" :max="Math.max(1, job.progress?.total ?? 1)" />
          <span>已分析 {{ job.progress?.processed ?? 0 }} / {{ job.progress?.total ?? 0 }} 段</span>
        </div>
      </div>
    </div>

    <div v-else-if="mode === 'camera'" class="daily-controls daily-camera-controls">
      <video ref="videoElement" class="daily-camera-preview" autoplay muted playsinline />
      <div class="daily-camera-actions">
        <button
          v-if="!cameraStatus?.running" type="button"
          class="ui-button ui-button-primary"
          :disabled="cameraStatus?.starting || cameraStatus?.stopping || startBlocked"
          @click="startCamera"
        >
          开始检测
        </button>
        <button
          v-else type="button" class="ui-button ui-button-danger"
          :disabled="cameraStatus?.stopping"
          @click="stopCamera"
        >
          停止
        </button>
        <p v-if="cameraStatus" class="daily-camera-status" role="status">
          已采集 {{ cameraStatus.captured }} 帧 · 分析中 {{ cameraStatus.pending }} 窗 ·
          已完成 {{ cameraStatus.completed }} 窗 · 跳过 {{ cameraStatus.skipped }} 窗
        </p>
      </div>
    </div>

    <div v-else class="daily-controls daily-rtsp-controls">
      <div class="daily-field daily-rtsp-source">
        <div class="daily-file-row">
          <span>RTSP 源</span>
          <button
            type="button" class="ui-button ui-button-secondary ui-button-small"
            :disabled="rtspBusy" @click="openRtspModal"
          >配置</button>
        </div>
        <p v-if="rtspSourceError" class="daily-rtsp-source-summary">{{ rtspSourceError }}</p>
        <p v-else-if="!rtspSource" class="daily-rtsp-source-summary">正在读取 RTSP 源…</p>
        <template v-else-if="rtspSource.configured">
          <p class="daily-rtsp-source-summary">
            <code>{{ rtspSource.url }}</code>
            <span v-if="rtspSource.note"> · 备注：{{ rtspSource.note }}</span>
          </p>
          <p class="daily-rtsp-source-summary">
            <span v-if="rtspSource.username_masked">用户名 {{ rtspSource.username_masked }}</span>
            <span v-else>未设置用户名</span>
            <span v-if="rtspSource.has_password"> · 密码已设置</span>
            <span v-else> · 未设置密码</span>
          </p>
        </template>
        <p v-else class="daily-rtsp-source-summary">尚未配置 RTSP 源，请点击“配置”填写拉流地址与凭据。</p>
      </div>
      <div class="daily-camera-actions daily-rtsp-actions">
        <span class="status-pill daily-rtsp-status" :class="rtspStateClass" role="status">
          {{ rtspStatusText }}
        </span>
        <button
          v-if="rtspSessionLive" type="button" class="ui-button ui-button-danger"
          :disabled="rtspStopPending" @click="stopRtspFlow"
        >{{ rtspStopPending ? '停止中…' : '停止' }}</button>
        <button
          v-else type="button" class="ui-button ui-button-primary"
          :disabled="rtspBusy || startBlocked" @click="startRtspFlow"
        >{{ rtsp.starting ? '连接中…' : '开始检测' }}</button>
        <p class="daily-rtsp-help">由服务端拉流分析，关闭页面后仍会继续；不采集音频。</p>
      </div>
      </div>
      </div>
    </section>

    <div class="daily-activity-layout">
      <section class="panel daily-activities">
        <div class="panel-header">
          <h2>时间线</h2>
          <span class="panel-caption">{{ timelineRows.length }} 条</span>
        </div>
        <div class="panel-body">
          <div v-if="timelineRows.length" class="review-table-wrap">
          <table class="review-table daily-review-table">
            <caption class="visually-hidden">全天活动时间线</caption>
            <thead>
              <tr>
                <th scope="col">时间段</th>
                <th scope="col">活动</th>
                <th scope="col">置信度</th>
                <th scope="col">证据</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="row in timelineRows" :key="row.event_id || `${row.window_id}-${row.start}`">
                <tr
                  class="activity-row"
                  :class="{ 'is-selected': selectedEventId === row.event_id }"
                  tabindex="0"
                  @click="toggleRow(row)"
                  @keydown.enter.prevent="toggleRow(row)"
                  @keydown.space.prevent="toggleRow(row)"
                >
                  <td data-label="时间段">{{ row.start }}–{{ row.end }}</td>
                  <td data-label="活动"><strong>{{ row.activity }}</strong></td>
                  <td data-label="置信度">
                    <span
                      class="status-pill"
                      :class="row.confidence === 'high' ? 'is-success' : row.confidence === 'medium' ? 'is-warning' : 'is-muted'"
                    >
                      {{ row.rowType === 'unknown' ? '未知' : row.confidence === 'high' ? '高' : row.confidence === 'medium' ? '中' : '低' }}
                    </span>
                  </td>
                  <td data-label="证据">
                    <span v-if="row.rowType === 'unknown'" class="daily-evidence-hint">
                      {{ row.error_detail || '未返回有效窗口' }}
                    </span>
                    <span v-else class="daily-evidence-hint">
                      {{ eventFrames(row.event_id).length }} 帧 · {{ row.evidence || '无文字证据' }}
                    </span>
                  </td>
                </tr>
                <tr v-if="selectedEventId === row.event_id" class="evidence-row">
                  <td colspan="4">
                    <div class="daily-evidence-panel">
                      <template v-if="eventFrames(row.event_id).length">
                        <img
                          v-for="frame in eventFrames(row.event_id)"
                          :key="frame.id"
                          :src="`/evidence/${frame.id}`"
                          :alt="`活动截图 第 ${frame.frame_index + 1} 帧`"
                        />
                      </template>
                      <p>{{ row.evidence || '模型未提供文字证据。' }}</p>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
          <div v-else class="empty-state">
            <h3>还没有活动记录</h3>
            <p>上传视频或开启摄像头后开始检测。</p>
          </div>
        </div>
      </section>

      <aside class="panel candidate-sidebar" aria-labelledby="candidate-title">
        <div class="panel-header">
          <h2 id="candidate-title">待确认</h2>
          <span class="panel-caption">{{ pendingCandidates.length }} 条</span>
        </div>
        <div class="panel-body">
          <div v-if="!pendingCandidates.length" class="empty-state is-compact">
            <p>暂无待确认</p>
          </div>
          <ul v-else class="candidate-list">
          <li v-for="item in pendingCandidates" :key="item.event_id" class="candidate-item">
            <p class="candidate-range">{{ item.start }}–{{ item.end }}</p>
            <p class="candidate-activity"><strong>{{ item.activity }}</strong></p>
            <p class="candidate-evidence">{{ item.evidence || '无文字证据' }}</p>
            <div class="candidate-actions">
              <button type="button" class="ui-button ui-button-primary ui-button-small" @click="adoptCandidate(item)">
                采纳
              </button>
              <button type="button" class="ui-button ui-button-ghost ui-button-small" @click="ignoreCandidate(item)">
                忽略
              </button>
            </div>
          </li>
        </ul>
        </div>
      </aside>
    </div>
    <RtspSourceModal :open="rtspModalOpen" @close="rtspModalOpen = false" @saved="onRtspSourceSaved" />
  </section>
</template>

<style scoped>
.daily-activity-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.daily-mode-switch {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.daily-error {
  padding: 10px 12px;
  border: 1px solid var(--danger, #c0392b);
  border-radius: 10px;
  color: var(--danger, #c0392b);
}

.daily-behavior-chips {
  min-width: 0;
}

.daily-behavior-chips-label {
  margin: 0 0 6px;
  color: var(--muted);
  font-size: 13px;
  font-weight: 600;
}

.daily-behavior-chip-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.daily-behavior-chip {
  /* 长行为名称换行展示，不裁切（禁用 line-clamp）。 */
  white-space: normal;
  word-break: break-word;
}

.daily-behavior-limit-warning {
  margin: 8px 0 0;
  color: var(--danger, #c0392b);
}

.daily-controls {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: flex-end;
}

.daily-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
}

.daily-file-row {
  display: flex;
  gap: 8px;
  align-items: center;
  min-width: 0;
}

.daily-file-name {
  min-width: 0;
  overflow-wrap: anywhere;
}

.daily-progress {
  display: flex;
  gap: 8px;
  align-items: center;
}

.daily-job-panel {
  display: flex;
  flex-basis: 100%;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.daily-job-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  min-width: 0;
}

.daily-job-id {
  overflow-wrap: anywhere;
}

.daily-job-id code {
  user-select: all;
}

.daily-copy-feedback,
.daily-retry-help {
  margin: 0;
  color: var(--muted);
}

.daily-retry-help {
  flex-basis: 100%;
}

.daily-camera-controls {
  align-items: flex-start;
}

.daily-camera-preview {
  width: min(320px, 100%);
  border-radius: 12px;
  background: #111;
}

.daily-camera-actions {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.daily-rtsp-controls {
  align-items: flex-start;
}

.daily-rtsp-source {
  flex: 1 1 280px;
  min-width: 0;
}

.daily-rtsp-source-summary {
  margin: 0;
  color: var(--muted);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.daily-rtsp-source-summary code {
  overflow-wrap: anywhere;
  word-break: break-all;
}

.daily-rtsp-actions {
  flex: 0 0 auto;
  max-width: 100%;
}

.daily-rtsp-help {
  max-width: 32rem;
  margin: 0;
  color: var(--muted);
  font-size: 13px;
}

.daily-activity-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(220px, 280px);
  gap: 16px;
  align-items: stretch;
}

@media (max-width: 760px) {
  .daily-activity-layout {
    grid-template-columns: minmax(0, 1fr);
  }
}

.daily-activities,
.candidate-sidebar {
  min-width: 0;
  min-height: 0;
}

.candidate-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.candidate-item {
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
}

.candidate-actions {
  display: flex;
  gap: 8px;
  margin-top: 8px;
}

.daily-evidence-panel {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: flex-start;
  padding: 8px 0;
}

.daily-evidence-panel img {
  max-width: 180px;
  border-radius: 8px;
}

.activity-row {
  cursor: pointer;
}

.activity-row:focus-visible {
  outline: 2px solid var(--accent, #2563eb);
  outline-offset: -2px;
}

.visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}
</style>
