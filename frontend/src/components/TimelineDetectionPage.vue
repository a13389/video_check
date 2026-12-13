<script setup>
import { computed, inject, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  createTimelineSession, finishTimelineSession, getRtspSource, getTimelineSession,
  listBehaviors, listTimelineSessions,
  recordSkippedWindow, sendHeartbeat, startRtspSession, stopTimelineSession, submitTimelineWindow,
} from '../api/timeline'
import { useCameraCapture } from '../composables/useCameraCapture'
import RtspSourceModal from './RtspSourceModal.vue'
import TimelineView from './TimelineView.vue'

const props = defineProps({
  segment: { type: Number, default: 15 },
  fps: { type: Number, default: 1 },
  workers: { type: Number, default: 1 },
})
const MIN_SEGMENT_SECONDS = 0.1
const MAX_WINDOW_FRAMES = 256
const MAX_WORKERS = 32
const RTSP_POLL_INTERVAL_MS = 2000
const RTSP_POLL_MAX_RETRIES = 3
const emit = defineEmits(['report', 'session-change', 'status-change'])
const analysisParameters = reactive({
  segment: props.segment,
  fps: props.fps,
  workers: props.workers,
})
const behaviors = ref([])
const selected = ref([])
const report = ref(null)
const errorMessage = ref('')
const storageWarnings = ref([])
const viewStatus = reactive({ starting: false, running: false, stopping: false, pending: 0, completed: 0, skipped: 0, captured: 0 })
let activeSessionId = null
let heartbeatTimer = null
let disposed = false

// ---- RTSP 摄像头（Task 8） ----
const sourceMode = ref('camera')
const rtspModalOpen = ref(false)
const rtspSource = ref(null)
const rtspSourceError = ref('')
const setModalOpen = inject('setModalOpen', () => {})
watch(rtspModalOpen, (open) => setModalOpen(open), { immediate: true })
// 会话状态独立于 report：切换画面来源后不会被上一条会话的状态污染徽章。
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
  return '选择行为后开始'
})

const rtspStateClass = computed(() => {
  const text = rtspStatusText.value
  if (text === '运行中') return 'is-success'
  if (text === '中断') return 'is-danger'
  if (text === '已停止' || text === '选择行为后开始') return 'is-muted'
  return 'is-warning'
})

watch(
  () => [rtsp.starting, rtsp.stopping, rtsp.status, rtsp.rtspStatus],
  () => {
    // 供 App.vue 的导航守卫识别 RTSP 会话占用；浏览器摄像头仍走 onStatus 回调。
    if (sourceMode.value !== 'rtsp') return
    emit('status-change', {
      starting: rtsp.starting,
      running: rtsp.status === 'running',
      stopping: rtsp.stopping || rtsp.status === 'stopping',
      pending: 0, completed: 0, skipped: 0, captured: 0,
      serverManaged: true,
    })
  },
)

const statusText = computed(() => {
  if (sourceMode.value === 'rtsp') return rtspStatusText.value
  if (viewStatus.starting) return '正在请求摄像头权限并创建会话'
  if (viewStatus.running) return '时间线检测中'
  if (viewStatus.stopping) return '正在完成会话收尾'
  if (viewStatus.pending) return '正在等待已提交窗口完成'
  if (report.value?.status === 'completed') return '本次会话已完成'
  return '选择行为后开始'
})

const sessionStateClass = computed(() => {
  if (sourceMode.value === 'rtsp') return rtspStateClass.value
  return viewStatus.running
    ? 'is-success'
    : (viewStatus.starting || viewStatus.stopping || viewStatus.pending ? 'is-warning' : 'is-muted')
})

const parametersLocked = computed(() => (
  viewStatus.starting || viewStatus.running || viewStatus.stopping || viewStatus.pending > 0 || rtspBusy.value
))

function validateAnalysisParameters() {
  const segment = Number(analysisParameters.segment)
  const fps = Number(analysisParameters.fps)
  const workers = Number(analysisParameters.workers)
  if (!Number.isFinite(segment) || segment <= 0) return '分段时长必须是大于 0 的有限数值。'
  if (segment < MIN_SEGMENT_SECONDS) return `分段时长不能小于 ${MIN_SEGMENT_SECONDS} 秒。`
  if (!Number.isFinite(fps) || fps <= 0) return '抽帧频率必须是大于 0 的有限数值。'
  if (!Number.isInteger(workers) || workers < 1) return '并发数必须是大于等于 1 的整数。'
  if (workers > MAX_WORKERS) return `并发数不能超过 ${MAX_WORKERS}。`
  if (segment * fps > MAX_WINDOW_FRAMES) return `分段时长 × 抽帧 FPS 不能超过 ${MAX_WINDOW_FRAMES} 帧。`
  return ''
}

function errorText(error) {
  return typeof error === 'string' ? error : error?.message || '时间线请求失败。'
}

function applyReport(payload, sessionId) {
  if (disposed || sessionId !== activeSessionId) return
  report.value = payload
  const warnings = payload.observations?.flatMap((item) => Object.values(item.evidence_errors || {})) || []
  storageWarnings.value = [...new Set(warnings)]
  emit('report', payload)
  emit('session-change', payload)
}

function clearHeartbeat() {
  window.clearInterval(heartbeatTimer)
  heartbeatTimer = null
}

function applyRtspReport(payload) {
  if (disposed) return
  rtsp.status = payload.status || ''
  rtsp.rtspStatus = payload.rtsp_status || ''
  applyReport(payload, payload.id ?? payload.session_id ?? activeSessionId)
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

function pollRtspSession(sessionId, generation, failures = 0, delay = RTSP_POLL_INTERVAL_MS) {
  // 轮询有效性只看本组件的代际与卸载状态：旧会话或已卸载页面的滞后响应
  // 不得覆盖新会话；瞬时失败按有界退避重试，不无限续订。
  if (!isCurrentRtspPoll(generation)) return
  clearRtspPoll()
  rtspPollTimer = window.setTimeout(async () => {
    rtspPollTimer = null
    if (!isCurrentRtspPoll(generation)) return
    try {
      const payload = await getTimelineSession(sessionId)
      if (!isCurrentRtspPoll(generation)) return
      applyRtspReport(payload)
      errorMessage.value = ''
      if (payload.status === 'completed' || payload.status === 'interrupted') return
      pollRtspSession(sessionId, generation)
    } catch (error) {
      if (!isCurrentRtspPoll(generation)) return
      const retry = failures + 1
      if (retry > RTSP_POLL_MAX_RETRIES) {
        errorMessage.value = `${errorText(error)} 已停止自动重试，请稍后刷新页面。`
        return
      }
      errorMessage.value = `${errorText(error)} 将自动重试（${retry}/${RTSP_POLL_MAX_RETRIES}）。`
      pollRtspSession(sessionId, generation, retry, RTSP_POLL_INTERVAL_MS * 2 ** (retry - 1))
    }
  }, delay)
}

function ensureRtspSource() {
  if (!rtspSourcePromise) {
    rtspSourcePromise = getRtspSource()
      .then((source) => {
        if (disposed) return
        rtspSource.value = source
      })
      .catch((error) => {
        if (disposed) return
        rtspSourceError.value = errorText(error)
      })
  }
  return rtspSourcePromise
}

function selectSource(mode) {
  if (parametersLocked.value || sourceMode.value === mode) return
  sourceMode.value = mode
  if (mode === 'rtsp') ensureRtspSource()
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
  // 浏览器摄像头流程（创建、运行、收尾、在途窗口）进行中时不接管。
  if (viewStatus.starting || viewStatus.running || viewStatus.stopping || viewStatus.pending > 0) return
  // 挂载列表可能早于一次新启动发出、晚于启动响应返回；只有自动挂载需要
  // 防抢占，显式 start 的响应必须能替换上一场已完成的会话。
  if (automatic && (rtsp.starting || rtsp.stopping || rtsp.sessionId)) return
  sourceMode.value = 'rtsp'
  ensureRtspSource()
  const sessionId = session.id ?? session.session_id ?? ''
  activeSessionId = sessionId
  rtsp.sessionId = sessionId
  applyRtspReport(session)
  if (rtsp.status === 'running' || rtsp.status === 'stopping') {
    pollRtspSession(sessionId, invalidateRtspPolling())
  }
}

function startRtspFlow() {
  if (rtspBusy.value) return rtspStartPromise || Promise.resolve()
  rtspStartPromise = (async () => {
    rtsp.starting = true
    try {
      const created = await startRtspSession({
        behavior_ids: selected.value,
        segment: Number(analysisParameters.segment),
        fps: Number(analysisParameters.fps),
        workers: Number(analysisParameters.workers),
        timezone: localTimezone,
      })
      if (disposed) return
      attachRtspSession(created)
    } catch (error) {
      if (!disposed) errorMessage.value = errorText(error)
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
    // 启动请求未决：等创建结果落地后再收尾，不留下无人认领的会话。
    if (rtspStartPromise) {
      try {
        await rtspStartPromise
      } catch {
        // 启动失败：无会话可停。
      }
    }
    if (disposed) return true
    if (rtsp.status === 'completed' || rtsp.status === 'interrupted') return true
    if (!rtsp.sessionId) return true
    rtsp.stopping = true
    invalidateRtspPolling()
    try {
      // 单次编排调用：服务端完成 stop → 等在途分析 → finish 并返回终态。
      const final = await stopTimelineSession(rtsp.sessionId)
      if (disposed) return true
      applyRtspReport(final)
      return final.status === 'completed' || final.status === 'interrupted'
    } catch (error) {
      if (disposed) return false
      errorMessage.value = errorText(error)
      // 会话可能仍在运行：恢复轮询等待最新状态。
      if (rtsp.status === 'running' || rtsp.status === 'stopping') {
        pollRtspSession(rtsp.sessionId, invalidateRtspPolling())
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

const capture = useCameraCapture({
  getConfig: () => ({
    segment: Number(analysisParameters.segment),
    fps: Number(analysisParameters.fps),
    workers: Number(analysisParameters.workers),
  }),
  beforeCapture: async ({ signal }) => {
    const created = await createTimelineSession({
      behavior_ids: selected.value,
      segment: Number(analysisParameters.segment),
      fps: Number(analysisParameters.fps),
      workers: Number(analysisParameters.workers),
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai',
    })
    activeSessionId = created.id
    report.value = created
    storageWarnings.value = []
    emit('session-change', created)
    clearHeartbeat()
    if (!signal.aborted) {
      heartbeatTimer = window.setInterval(() => {
        if (activeSessionId !== created.id || signal.aborted) return
        sendHeartbeat(created.id, capture.status.lastAllocatedEnd, capture.status.captured).catch(() => {})
      }, 10000)
    }
    return created
  },
  submitWindow: async (window) => {
    const payload = await submitTimelineWindow(window.context.id, window, { signal: window.signal })
    applyReport(payload, window.context.id)
  },
  recordSkipped: async (window, reasonType, reason) => {
    const payload = await recordSkippedWindow(window.context.id, window, reasonType, reason)
    applyReport(payload, window.context.id)
  },
  stopSession: async (context, offsets) => {
    const payload = await stopTimelineSession(context.id, offsets.endOffset, offsets.lastAllocatedEnd)
    applyReport(payload, context.id)
  },
  finishSession: async (context) => {
    const payload = await finishTimelineSession(context.id)
    applyReport(payload, context.id)
    if (activeSessionId === context.id) clearHeartbeat()
  },
  onStatus: (status) => {
    Object.assign(viewStatus, status)
    emit('status-change', { ...viewStatus })
  },
  onError: (error) => { errorMessage.value = errorText(error) },
})

const videoElement = capture.videoElement
const localTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai'

async function start() {
  if (viewStatus.starting || viewStatus.running || viewStatus.stopping) return
  errorMessage.value = ''
  if (!selected.value.length) {
    errorMessage.value = '请至少选择一个行为。'
    return
  }
  const parameterError = validateAnalysisParameters()
  if (parameterError) {
    errorMessage.value = parameterError
    return
  }
  if (sourceMode.value === 'rtsp') {
    await startRtspFlow()
    return
  }
  await capture.start()
}

async function stop() {
  if (sourceMode.value === 'rtsp') return stopRtspFlow()
  const stopped = await capture.stop()
  if (!viewStatus.running) clearHeartbeat()
  return stopped && (!activeSessionId || report.value?.status === 'completed')
}

function toggleBehavior(id) {
  selected.value = selected.value.includes(id)
    ? selected.value.filter((item) => item !== id)
    : [...selected.value, id].slice(0, 8)
}

onMounted(async () => {
  try {
    behaviors.value = await listBehaviors()
    selected.value = behaviors.value.filter((item) => item.default_selected).map((item) => item.id)
  } catch (error) {
    errorMessage.value = errorText(error)
  }
  try {
    // 浏览器可能中途关闭：发现运行中的 RTSP 会话时自动接管展示。
    const listing = await listTimelineSessions({ source: 'rtsp_camera' })
    if (disposed) return
    const active = (listing?.items || []).find(
      (item) => item.status === 'running' || item.status === 'stopping',
    )
    if (active) attachRtspSession(active, { automatic: true })
  } catch {
    // 列表读取失败不阻断页面，重新加载后可重试。
  }
})
onBeforeUnmount(() => {
  disposed = true
  clearHeartbeat()
  rtspPollGeneration += 1
  clearRtspPoll()
})
defineExpose({ start, stop })
</script>

<template>
  <div class="timeline-detection-page">
    <section class="page-intro timeline-page-intro" aria-labelledby="timeline-page-title">
      <div>
        <p class="eyebrow">FAMILY TIMELINE</p>
        <h1 id="timeline-page-title">家庭行为时间线</h1>
      </div>
      <p>选择关注的行为，将近实时画面整理为可核对的事件、候选与未知区间。</p>
    </section>
    <section class="panel timeline-capture-panel">
      <div class="panel-header">
        <div class="timeline-panel-title">
          <span class="section-number">LIVE</span>
          <h2>实时检测</h2>
        </div>
        <span
          class="timeline-session-state status-pill"
          :class="sessionStateClass"
          role="status"
        >{{ statusText }}</span>
      </div>
      <div class="panel-body timeline-panel-body">
        <div class="timeline-preparation" :class="{ 'is-running': viewStatus.running }">
          <div class="source-switch" role="group" aria-label="画面来源">
            <button
              type="button"
              :class="{ active: sourceMode === 'camera' }"
              :aria-pressed="sourceMode === 'camera'"
              :disabled="parametersLocked"
              @click="selectSource('camera')"
            >浏览器摄像头</button>
            <button
              type="button"
              :class="{ active: sourceMode === 'rtsp' }"
              :aria-pressed="sourceMode === 'rtsp'"
              :disabled="parametersLocked"
              @click="selectSource('rtsp')"
            >RTSP 摄像头</button>
          </div>
          <fieldset class="timeline-behavior-picker" :disabled="parametersLocked">
            <legend>
              <span>选择本次要分析的行为</span>
              <small>最多 8 个 · 已选 {{ selected.length }} 个</small>
            </legend>
            <label
              v-for="behavior in behaviors" :key="behavior.id"
              class="timeline-behavior-option" :class="{ 'is-selected': selected.includes(behavior.id) }"
            >
              <input
                type="checkbox" :checked="selected.includes(behavior.id)"
                @change="toggleBehavior(behavior.id)"
              />
              <span class="behavior-option-copy">
                <strong>{{ behavior.name }}</strong>
                <small>{{ behavior.kind === 'continuous' ? '持续行为' : '短时事件' }}</small>
              </span>
              <span class="behavior-option-check" aria-hidden="true">✓</span>
            </label>
          </fieldset>
          <fieldset class="parameter-section timeline-analysis-parameters" :disabled="parametersLocked">
            <legend class="visually-hidden">分析参数</legend>
            <div class="parameter-heading">
              <h3>分析参数</h3>
              <span>本次选择的全部行为共用这些参数</span>
            </div>
            <div class="field-grid parameter-grid">
              <div class="field-group">
                <label for="timeline-segment">分段（秒）</label>
                <input id="timeline-segment" v-model.number="analysisParameters.segment" type="number" min="0.1" step="0.1" required />
              </div>
              <div class="field-group">
                <label for="timeline-fps">抽帧 FPS</label>
                <input id="timeline-fps" v-model.number="analysisParameters.fps" type="number" min="0.1" step="0.1" required />
              </div>
              <div class="field-group">
                <label for="timeline-workers">并发数</label>
                <input id="timeline-workers" v-model.number="analysisParameters.workers" type="number" min="1" :max="MAX_WORKERS" step="1" required />
              </div>
            </div>
            <p class="field-help">分段 × FPS 不得超过 256 帧，并发数最多 32。</p>
          </fieldset>
          <template v-if="sourceMode === 'camera'">
            <p class="field-help">仅在点击开始后调用摄像头，不采集音频。截图只从实际送检帧中保留。</p>
          </template>
          <template v-else>
            <div class="field-group">
              <div class="field-label-row">
                <label>RTSP 源</label>
                <button type="button" class="ui-button ui-button-secondary" :disabled="rtspBusy" @click="openRtspModal">配置</button>
              </div>
              <p v-if="rtspSourceError" class="saved-key-preview">{{ rtspSourceError }}</p>
              <p v-else-if="!rtspSource" class="saved-key-preview">正在读取 RTSP 源…</p>
              <template v-else-if="rtspSource.configured">
                <p class="saved-key-preview">
                  <code>{{ rtspSource.url }}</code>
                  <span v-if="rtspSource.note"> · 备注：{{ rtspSource.note }}</span>
                </p>
                <p class="saved-key-preview">
                  <span v-if="rtspSource.username_masked">用户名 {{ rtspSource.username_masked }}</span>
                  <span v-else>未设置用户名</span>
                  <span v-if="rtspSource.has_password"> · 密码已设置</span>
                  <span v-else> · 未设置密码</span>
                </p>
              </template>
              <p v-else class="saved-key-preview">尚未配置 RTSP 源，请点击“配置”填写拉流地址与凭据。</p>
            </div>
            <p class="field-help">点击开始后由服务端从 RTSP 摄像头拉流分析，不采集音频。截图只从实际送检帧中保留。</p>
          </template>
        </div>
        <div class="timeline-live-grid" :class="{ 'is-running': viewStatus.running }">
          <video ref="videoElement" v-show="viewStatus.running" class="timeline-preview" autoplay muted playsinline aria-label="时间线摄像头预览" />
          <div class="timeline-session-controls">
            <div v-if="sourceMode === 'camera'" class="timeline-status-strip" aria-label="会话实时统计">
              <span class="timeline-metric" data-metric="captured"><span>已采集 </span><strong>{{ viewStatus.captured }}</strong><small>帧</small></span>
              <span class="timeline-metric" data-metric="pending"><span>待分析 </span><strong>{{ viewStatus.pending }}</strong><small>窗口</small></span>
              <span class="timeline-metric" data-metric="skipped"><span>已跳过 </span><strong>{{ viewStatus.skipped }}</strong><small>窗口</small></span>
              <span class="timeline-metric" data-metric="completed"><span>已完成 </span><strong>{{ viewStatus.completed }}</strong><small>窗口</small></span>
            </div>
            <p v-if="report" class="timeline-session-meta">会话 <code>{{ report.id || report.session_id }}</code><span>{{ report.status }}</span></p>
            <div class="timeline-actions">
              <template v-if="sourceMode === 'camera'">
                <button v-if="!viewStatus.running" class="ui-button ui-button-primary" type="button" :disabled="viewStatus.starting || viewStatus.stopping || viewStatus.pending > 0" @click="start">开始时间线检测</button>
                <button v-else class="ui-button ui-button-danger" type="button" @click="stop">停止并完成会话</button>
              </template>
              <template v-else>
                <button
                  v-if="rtspSessionLive" class="ui-button ui-button-danger" type="button"
                  :disabled="rtspStopPending" @click="stop"
                >{{ rtspStopPending ? '停止中…' : '停止并完成会话' }}</button>
                <button
                  v-else class="ui-button ui-button-primary" type="button"
                  :disabled="rtspBusy" @click="start"
                >{{ rtsp.starting ? '连接中…' : '开始时间线检测' }}</button>
              </template>
            </div>
          </div>
        </div>
        <div v-if="errorMessage" class="form-error" role="alert">{{ errorMessage }}</div>
        <div v-if="storageWarnings.length" class="storage-warning" role="alert">
          截图保存告警：{{ storageWarnings.join('；') }}。文字结果仍会保留。
        </div>
        <TimelineView
          v-if="report" :report="report" :timezone="report.timezone || localTimezone"
          :readonly="report.status === 'running' || report.status === 'stopping'"
        />
      </div>
    </section>
    <RtspSourceModal :open="rtspModalOpen" @close="rtspModalOpen = false" @saved="onRtspSourceSaved" />
  </div>
</template>
