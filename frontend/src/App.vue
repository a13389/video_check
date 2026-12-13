<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, provide, reactive, ref } from 'vue'
import DetectionResult from './components/DetectionResult.vue'
import CameraDetection from './components/CameraDetection.vue'
import SettingsPage from './components/SettingsPage.vue'
import BehaviorManagementPage from './components/BehaviorManagementPage.vue'
import TimelineDetectionPage from './components/TimelineDetectionPage.vue'
import TimelineHistoryPage from './components/TimelineHistoryPage.vue'
import DailyActivityPage from './components/DailyActivityPage.vue'

const currentPage = ref('detection')
const navigationOpen = ref(false)
const navigationStopping = ref(false)
const navigationMenuButton = ref(null)
const navigationCloseButton = ref(null)
const modalOpen = ref(false)
provide('setModalOpen', (open) => { modalOpen.value = open })
const selectedFile = ref(null)
const previewUrl = ref('')
const fileInput = ref(null)
const resultPanel = ref(null)
const isDragging = ref(false)
const analyzing = ref(false)
const report = ref(null)
const sourceMode = ref('upload')
const cameraPanel = ref(null)
const cameraStatus = reactive({
  starting: false,
  running: false,
  pending: 0,
  completed: 0,
  skipped: 0,
  captured: 0,
})
const cameraBusy = computed(
  () => cameraStatus.starting || cameraStatus.running || cameraStatus.pending > 0,
)
const timelinePanel = ref(null)
const timelineStatus = reactive({
  starting: false,
  running: false,
  stopping: false,
  pending: 0,
  completed: 0,
  skipped: 0,
  captured: 0,
  serverManaged: false,
})
const timelineBusy = computed(
  () => timelineStatus.starting || timelineStatus.running || timelineStatus.stopping || timelineStatus.pending > 0,
)
const timelineSessionStatus = ref('')
const timelineNeedsStop = computed(
  () => !timelineStatus.serverManaged
    && (timelineBusy.value || (timelineSessionStatus.value && timelineSessionStatus.value !== 'completed')),
)
const errorMessage = ref('')
const elapsedSeconds = ref(0)
const health = ref('checking')

const form = reactive({
  behavior: '有人摔倒',
  segment: 15,
  fps: 1,
  workers: 4,
})

const healthLabel = computed(() => ({
  checking: '正在连接服务',
  online: '检测服务正常',
  offline: '检测服务未连接',
}[health.value]))

const elapsedLabel = computed(() => {
  const minutes = Math.floor(elapsedSeconds.value / 60)
  const seconds = elapsedSeconds.value % 60
  return minutes > 0 ? `${minutes} 分 ${seconds} 秒` : `${seconds} 秒`
})

const submitLabel = computed(() => {
  if (sourceMode.value === 'camera') {
    if (cameraStatus.running) return '停止摄像头检测'
    if (cameraStatus.starting) return '正在启动摄像头…'
    if (cameraStatus.pending) return '正在完成已提交分段…'
    return '开始摄像头检测'
  }
  return analyzing.value ? '正在分析视频…' : '开始检测'
})

let elapsedTimer
let dragDepth = 0
let previousBodyOverflow = ''

function openNavigation() {
  if (navigationOpen.value) return
  previousBodyOverflow = document.body.style.overflow
  navigationOpen.value = true
  document.body.style.overflow = 'hidden'
  nextTick(() => navigationCloseButton.value?.focus())
}

function closeNavigation(restoreFocus = true) {
  if (!navigationOpen.value) return
  navigationOpen.value = false
  document.body.style.overflow = previousBodyOverflow
  if (restoreFocus) nextTick(() => navigationMenuButton.value?.focus())
}

function handleNavigationKeydown(event) {
  if (!navigationOpen.value) return
  if (event.key === 'Escape') {
    event.preventDefault()
    closeNavigation()
    return
  }
  if (event.key !== 'Tab') return
  const sidebar = document.getElementById('primary-sidebar')
  const focusable = [...(sidebar?.querySelectorAll('a[href], button:not(:disabled), [tabindex]:not([tabindex="-1"])') || [])]
  if (!focusable.length) return
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  const active = document.activeElement
  if (event.shiftKey && (active === first || !sidebar.contains(active))) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && (active === last || !sidebar.contains(active))) {
    event.preventDefault()
    first.focus()
  }
}

function handleViewportResize() {
  if (window.innerWidth > 760 && navigationOpen.value) closeNavigation(false)
}

function formatFileSize(bytes) {
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB']
  let size = bytes / 1024
  let unit = units[0]
  for (let index = 1; index < units.length && size >= 1024; index += 1) {
    size /= 1024
    unit = units[index]
  }
  return `${size.toFixed(size >= 10 ? 1 : 2)} ${unit}`
}

function selectFile(file) {
  if (!file) return
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
  selectedFile.value = file
  previewUrl.value = URL.createObjectURL(file)
  report.value = null
  errorMessage.value = ''
}

function handleFileChange(event) {
  selectFile(event.target.files?.[0])
  event.target.value = ''
}

function handleDrop(event) {
  dragDepth = 0
  isDragging.value = false
  selectFile(event.dataTransfer?.files?.[0])
}

function handleDragEnter() {
  dragDepth += 1
  isDragging.value = true
}

function handleDragLeave() {
  dragDepth = Math.max(0, dragDepth - 1)
  if (dragDepth === 0) isDragging.value = false
}

function clearFile() {
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
  selectedFile.value = null
  previewUrl.value = ''
  report.value = null
}

function selectSource(mode) {
  if (cameraBusy.value || sourceMode.value === mode) return
  sourceMode.value = mode
  report.value = null
  errorMessage.value = ''
}

function handleCameraStatus(payload) {
  Object.assign(cameraStatus, payload)
}

function handleCameraReport(payload) {
  report.value = payload
}

function handleTimelineStatus(payload) {
  Object.assign(timelineStatus, payload, { serverManaged: payload.serverManaged === true })
}

const dailyPanel = ref(null)
const dailyStatus = reactive({
  starting: false,
  running: false,
  stopping: false,
  pending: 0,
  serverManaged: false,
})
const dailyNeedsStop = computed(
  () => !dailyStatus.serverManaged
    && (dailyStatus.starting || dailyStatus.running || dailyStatus.stopping || dailyStatus.pending > 0),
)

function handleDailyStatus(payload) {
  Object.assign(dailyStatus, payload, { serverManaged: payload.serverManaged === true })
}

function handleTimelineSession(payload) {
  timelineSessionStatus.value = payload?.status || ''
}

async function navigateTo(page) {
  if (navigationStopping.value) return
  if (page !== 'detection' && (analyzing.value || cameraBusy.value)) return
  if (currentPage.value === 'timeline' && page !== 'timeline' && timelineNeedsStop.value) {
    navigationStopping.value = true
    try {
      const stopped = await timelinePanel.value?.stop()
      if (stopped !== true) return
    } finally {
      navigationStopping.value = false
    }
  }
  if (currentPage.value === 'daily' && page !== 'daily' && dailyNeedsStop.value) {
    navigationStopping.value = true
    try {
      const stopped = await dailyPanel.value?.stop()
      if (stopped !== true) return
    } finally {
      navigationStopping.value = false
    }
  }
  currentPage.value = page
  closeNavigation()
}

function showConfiguration() {
  return navigateTo('configuration')
}

function showDetection() {
  return navigateTo('detection')
}

function showBehaviors() {
  return navigateTo('behaviors')
}

function showTimeline() {
  return navigateTo('timeline')
}

function showDaily() {
  return navigateTo('daily')
}

function showHistory() {
  return navigateTo('history')
}

async function checkHealth() {
  health.value = 'checking'
  try {
    const response = await fetch('/health')
    health.value = response.ok ? 'online' : 'offline'
  } catch {
    health.value = 'offline'
  }
}

function validateForm() {
  if (sourceMode.value === 'upload' && !selectedFile.value) return '请先选择需要检测的视频。'
  if (!form.behavior.trim()) return '请填写要检测的行为。'
  if (!Number.isFinite(Number(form.segment)) || !(Number(form.segment) > 0)) {
    return '分段时长必须是大于 0 的有限数值。'
  }
  if (!Number.isFinite(Number(form.fps)) || !(Number(form.fps) > 0)) {
    return '抽帧频率必须是大于 0 的有限数值。'
  }
  if (!Number.isInteger(Number(form.workers)) || Number(form.workers) < 1) {
    return '并发数必须是大于等于 1 的整数。'
  }
  return ''
}

function apiErrorMessage(payload, status) {
  const detail = payload?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return `参数校验失败：${detail.map((item) => item.msg).join('；')}`
  }
  return `检测请求失败（HTTP ${status}），请稍后重试。`
}

async function submitDetection() {
  if (analyzing.value) return
  if (sourceMode.value === 'camera') {
    if (cameraStatus.running) {
      cameraPanel.value?.stop()
      return
    }
    if (cameraStatus.starting || cameraStatus.pending) return
    errorMessage.value = validateForm()
    if (errorMessage.value) return
    report.value = null
    await cameraPanel.value?.start()
    return
  }

  errorMessage.value = validateForm()
  if (errorMessage.value) return

  const body = new FormData()
  body.append('video', selectedFile.value, selectedFile.value.name)
  body.append('behavior', form.behavior.trim())
  body.append('segment', String(form.segment))
  body.append('fps', String(form.fps))
  body.append('workers', String(form.workers))

  analyzing.value = true
  report.value = null
  elapsedSeconds.value = 0
  const startedAt = Date.now()
  elapsedTimer = window.setInterval(() => {
    elapsedSeconds.value = Math.floor((Date.now() - startedAt) / 1000)
  }, 1000)

  try {
    const response = await fetch('/detect', { method: 'POST', body })
    const payload = await response.json().catch(() => null)
    if (!response.ok) throw new Error(apiErrorMessage(payload, response.status))
    if (!payload || typeof payload !== 'object') throw new Error('服务返回了无法识别的结果。')
    report.value = payload
    health.value = 'online'

    await nextTick()
    if (window.innerWidth < 1000) {
      const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
      resultPanel.value?.scrollIntoView({ behavior: reduceMotion ? 'auto' : 'smooth', block: 'start' })
    }
  } catch (error) {
    errorMessage.value = error instanceof TypeError
      ? '无法连接检测服务，请确认 FastAPI 已在 8000 端口启动。'
      : error.message
  } finally {
    window.clearInterval(elapsedTimer)
    analyzing.value = false
  }
}

function downloadReport() {
  if (!report.value) return
  const blob = new Blob([JSON.stringify(report.value, null, 2)], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = 'video-detection-report.json'
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

onMounted(() => {
  checkHealth()
  window.addEventListener('keydown', handleNavigationKeydown)
  window.addEventListener('resize', handleViewportResize)
})

onBeforeUnmount(() => {
  closeNavigation(false)
  window.removeEventListener('keydown', handleNavigationKeydown)
  window.removeEventListener('resize', handleViewportResize)
  window.clearInterval(elapsedTimer)
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
})
</script>

<template>
  <div class="app-shell">
    <header class="mobile-header" :inert="modalOpen ? true : undefined">
      <button
        id="navigation-menu"
        ref="navigationMenuButton"
        class="icon-button navigation-menu-button"
        type="button"
        aria-label="打开导航"
        aria-controls="primary-sidebar"
        :aria-expanded="navigationOpen"
        @click="openNavigation"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16" stroke-linecap="round" /></svg>
      </button>
      <a class="brand" href="/" aria-label="视频行为检测台首页" @click.prevent="showDetection">
        <span class="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">
            <rect x="3" y="5" width="14" height="14" rx="3" />
            <path d="m17 10 4-2v8l-4-2" stroke-linejoin="round" />
            <path d="m9 9 4 3-4 3V9Z" stroke-linejoin="round" />
          </svg>
        </span>
        <span><strong>视频行为检测台</strong><small>VISION BEHAVIOR REVIEW</small></span>
      </a>
      <button class="health-badge mobile-health" :class="`health-${health}`" type="button" @click="checkHealth" title="点击重新检查服务状态">
        <span class="health-dot" aria-hidden="true"></span>
        {{ healthLabel }}
      </button>
    </header>
    <div v-if="navigationOpen" class="navigation-backdrop" aria-hidden="true" @click="closeNavigation()"></div>
    <aside
      id="primary-sidebar"
      class="site-sidebar"
      :class="{ 'is-open': navigationOpen }"
      :role="navigationOpen ? 'dialog' : undefined"
      :aria-modal="navigationOpen ? 'true' : undefined"
      :inert="modalOpen ? true : undefined"
      aria-label="主导航侧栏"
    >
      <div class="sidebar-inner">
        <div class="sidebar-heading">
        <a class="brand" href="/" aria-label="视频行为检测台首页" @click.prevent="showDetection">
          <span class="brand-mark" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">
              <rect x="3" y="5" width="14" height="14" rx="3" />
              <path d="m17 10 4-2v8l-4-2" stroke-linejoin="round" />
              <path d="m9 9 4 3-4 3V9Z" stroke-linejoin="round" />
            </svg>
          </span>
          <span>
            <strong>视频行为检测台</strong>
            <small>VISION BEHAVIOR REVIEW</small>
          </span>
        </a>
        <button id="navigation-close" ref="navigationCloseButton" class="icon-button navigation-close" type="button" aria-label="关闭导航" @click="closeNavigation()">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18" stroke-linecap="round" /></svg>
        </button>
        </div>
        <nav class="main-nav" aria-label="主导航">
          <button
            type="button"
            :class="{ active: currentPage === 'detection' }"
            :aria-current="currentPage === 'detection' ? 'page' : undefined"
            :disabled="navigationStopping"
            @click="showDetection"
          >
            视频检测
          </button>
          <button
            type="button"
            :class="{ active: currentPage === 'timeline' }"
            :aria-current="currentPage === 'timeline' ? 'page' : undefined"
            :disabled="navigationStopping || analyzing || cameraBusy"
            @click="showTimeline"
          >
            家庭时间线
          </button>
          <button
            type="button"
            :class="{ active: currentPage === 'daily' }"
            :aria-current="currentPage === 'daily' ? 'page' : undefined"
            :disabled="navigationStopping || analyzing || cameraBusy"
            @click="showDaily"
          >
            全天时间线
          </button>
          <button
            type="button"
            :class="{ active: currentPage === 'history' }"
            :aria-current="currentPage === 'history' ? 'page' : undefined"
            :disabled="navigationStopping || analyzing || cameraBusy"
            @click="showHistory"
          >
            历史时间线
          </button>
          <button
            type="button"
            :class="{ active: currentPage === 'behaviors' }"
            :aria-current="currentPage === 'behaviors' ? 'page' : undefined"
            :disabled="navigationStopping || analyzing || cameraBusy"
            @click="showBehaviors"
          >
            行为管理
          </button>
          <button
            type="button"
            :class="{ active: currentPage === 'configuration' }"
            :aria-current="currentPage === 'configuration' ? 'page' : undefined"
            :disabled="navigationStopping || analyzing || cameraBusy"
            :title="analyzing || cameraBusy ? '检测完成后可修改模型配置' : undefined"
            @click="showConfiguration"
          >
            模型配置
          </button>
        </nav>
        <button class="health-badge sidebar-health" :class="`health-${health}`" type="button" @click="checkHealth" title="点击重新检查服务状态">
          <span class="health-dot" aria-hidden="true"></span>
          {{ healthLabel }}
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M20 11a8 8 0 1 0-2.3 6" stroke-linecap="round" />
            <path d="M20 5v6h-6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </div>
    </aside>
    <div class="app-content">
    <main class="page-container">
      <SettingsPage v-if="currentPage === 'configuration'" @back="showDetection" />
      <BehaviorManagementPage v-else-if="currentPage === 'behaviors'" @back="showDetection" />
      <TimelineDetectionPage
        v-else-if="currentPage === 'timeline'"
        ref="timelinePanel"
        @status-change="handleTimelineStatus"
        @session-change="handleTimelineSession"
      />
      <TimelineHistoryPage v-else-if="currentPage === 'history'" />
      <DailyActivityPage
        v-else-if="currentPage === 'daily'"
        ref="dailyPanel"
        @status-change="handleDailyStatus"
      />
      <template v-else>
      <section class="page-intro" aria-labelledby="page-title">
        <div>
          <p class="eyebrow">VIDEO INTELLIGENCE</p>
          <h1 id="page-title">上传视频或调用摄像头，定位目标行为</h1>
        </div>
        <p>通过抽帧与视觉模型逐段分析上传视频或本机摄像头画面，找到行为发生的时间范围和画面证据。</p>
      </section>

      <div class="source-switch" role="group" aria-label="检测画面来源">
        <button
          type="button"
          :class="{ active: sourceMode === 'upload' }"
          :aria-pressed="sourceMode === 'upload'"
          :disabled="analyzing || cameraBusy"
          @click="selectSource('upload')"
        >
          上传视频
        </button>
        <button
          type="button"
          :class="{ active: sourceMode === 'camera' }"
          :aria-pressed="sourceMode === 'camera'"
          :disabled="analyzing || cameraBusy"
          @click="selectSource('camera')"
        >
          本机摄像头
        </button>
      </div>

      <div class="workspace">
        <section class="panel settings-panel" aria-labelledby="settings-title">
          <div class="panel-header">
            <div>
              <span class="section-number">01</span>
              <h2 id="settings-title">检测设置</h2>
            </div>
            <span class="panel-caption">{{ sourceMode === 'camera' ? '摄像头与参数' : '上传与参数' }}</span>
          </div>

          <form class="panel-body" @submit.prevent="submitDetection">
            <fieldset class="form-fields" :disabled="analyzing || cameraBusy">
              <div v-if="sourceMode === 'upload'" class="field-group">
                <div class="field-label-row">
                  <label id="video-label">视频文件 <span aria-hidden="true">*</span></label>
                  <button v-if="selectedFile" class="text-button" type="button" @click="fileInput?.click()">更换视频</button>
                </div>
                <input
                  ref="fileInput"
                  class="visually-hidden"
                  type="file"
                  tabindex="-1"
                  accept="video/*,.mkv,.avi"
                  aria-labelledby="video-label"
                  @change="handleFileChange"
                />

                <button
                  v-if="!selectedFile"
                  class="upload-zone"
                  :class="{ 'is-dragging': isDragging }"
                  type="button"
                  aria-describedby="upload-help"
                  @click="fileInput?.click()"
                  @dragenter.prevent="handleDragEnter"
                  @dragover.prevent
                  @dragleave.prevent="handleDragLeave"
                  @drop.prevent="handleDrop"
                >
                  <span class="upload-icon" aria-hidden="true">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
                      <path d="M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5" stroke-linecap="round" stroke-linejoin="round" />
                      <path d="M5 14v4a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-4" stroke-linecap="round" />
                    </svg>
                  </span>
                  <strong>点击选择或拖拽视频到这里</strong>
                  <span>MP4、MOV、MKV、AVI 等常见格式</span>
                </button>

                <div v-else class="selected-video">
                  <video :src="previewUrl" controls playsinline :aria-label="`预览 ${selectedFile.name}`" />
                  <div class="file-info">
                    <span class="file-icon" aria-hidden="true">
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">
                        <rect x="3" y="5" width="18" height="14" rx="3" />
                        <path d="m10 9 5 3-5 3V9Z" stroke-linejoin="round" />
                      </svg>
                    </span>
                    <div>
                      <strong :title="selectedFile.name">{{ selectedFile.name }}</strong>
                      <span>{{ formatFileSize(selectedFile.size) }}</span>
                    </div>
                    <button class="icon-button" type="button" aria-label="移除已选视频" @click="clearFile">
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                        <path d="M6 6l12 12M18 6 6 18" stroke-linecap="round" />
                      </svg>
                    </button>
                  </div>
                </div>
                <p id="upload-help" class="field-help">视频仅在浏览器本地预览，并随请求上传至检测服务。</p>
              </div>

              <CameraDetection
                v-else
                ref="cameraPanel"
                :behavior="form.behavior"
                :segment="Number(form.segment)"
                :fps="Number(form.fps)"
                :workers="Number(form.workers)"
                @report="handleCameraReport"
                @error="errorMessage = $event"
                @status-change="handleCameraStatus"
              />

              <div class="field-group">
                <label for="behavior">目标行为 <span aria-hidden="true">*</span></label>
                <input
                  id="behavior"
                  v-model="form.behavior"
                  type="text"
                  required
                  maxlength="200"
                  placeholder="例如：有人摔倒"
                  autocomplete="off"
                />
                <p class="field-help">描述具体、可见的行为，避免仅使用情绪或意图判断。</p>
              </div>

              <div class="model-config-link">
                <div>
                  <strong>模型服务与 API Key</strong>
                  <span>已在独立配置页中统一管理</span>
                </div>
                <button type="button" :disabled="analyzing || cameraBusy" @click="showConfiguration">前往配置</button>
              </div>

              <div class="parameter-section">
                <div class="parameter-heading">
                  <h3>分析参数</h3>
                  <span>默认值适用于大多数短视频</span>
                </div>
                <div class="field-grid parameter-grid">
                  <div class="field-group">
                    <label for="segment">分段（秒）</label>
                    <input id="segment" v-model.number="form.segment" type="number" min="0.1" step="0.1" required />
                  </div>
                  <div class="field-group">
                    <label for="fps">抽帧 FPS</label>
                    <input id="fps" v-model.number="form.fps" type="number" min="0.1" step="0.1" required />
                  </div>
                  <div class="field-group">
                    <label for="workers">并发数</label>
                    <input id="workers" v-model.number="form.workers" type="number" min="1" step="1" required />
                  </div>
                </div>
              </div>
            </fieldset>

            <div v-if="errorMessage" class="form-error" role="alert">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <circle cx="12" cy="12" r="9" />
                <path d="M12 7v6m0 4v.1" stroke-linecap="round" />
              </svg>
              <span>{{ errorMessage }}</span>
            </div>

            <button
              class="submit-button"
              :class="{ 'camera-stop-button': sourceMode === 'camera' && cameraStatus.running }"
              type="submit"
              :disabled="analyzing || cameraStatus.starting || (sourceMode === 'camera' && cameraStatus.pending > 0 && !cameraStatus.running)"
            >
              <svg v-if="analyzing" class="spinner" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                <path d="M21 12a9 9 0 1 1-6.2-8.6" stroke-linecap="round" />
              </svg>
              <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <circle cx="10.5" cy="10.5" r="6.5" />
                <path d="m15.5 15.5 4 4M8 10.5h5m-2.5-2.5v5" stroke-linecap="round" />
              </svg>
              {{ submitLabel }}
            </button>
            <p class="submit-note">{{ sourceMode === 'camera' ? '摄像头按时间窗口近实时分析；停止后会立即释放设备。' : '检测期间请保持页面打开，长视频可能需要数分钟。' }}</p>
          </form>
        </section>

        <section ref="resultPanel" class="panel result-panel" aria-labelledby="result-title" :aria-busy="analyzing || cameraBusy">
          <div class="panel-header result-header">
            <div>
              <span class="section-number">02</span>
              <h2 id="result-title">检测结果</h2>
            </div>
            <div class="result-actions">
              <span v-if="analyzing" class="result-state state-running">分析中</span>
              <span v-else-if="sourceMode === 'camera' && cameraStatus.starting" class="result-state state-running">启动摄像头</span>
              <span v-else-if="sourceMode === 'camera' && cameraStatus.running" class="result-state state-running">持续检测中</span>
              <span v-else-if="sourceMode === 'camera' && cameraStatus.pending" class="result-state state-running">完成已提交分段</span>
              <span v-else-if="report" class="result-state state-complete">{{ sourceMode === 'camera' ? '本次会话' : '已完成' }}</span>
              <span v-else class="result-state">等待检测</span>
              <button v-if="report && !analyzing && !cameraBusy" class="download-button" type="button" @click="downloadReport">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                  <path d="M12 4v11m0 0 4-4m-4 4-4-4M5 19h14" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
                下载 JSON
              </button>
            </div>
          </div>

          <div class="panel-body result-body">
            <div v-if="analyzing" class="loading-state" role="status" aria-live="polite">
              <span class="loading-visual" aria-hidden="true">
                <svg class="loading-ring" viewBox="0 0 48 48" fill="none">
                  <circle cx="24" cy="24" r="20" />
                  <path d="M44 24a20 20 0 0 0-20-20" />
                </svg>
                <svg class="loading-play" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
                  <path d="m9 7 8 5-8 5V7Z" stroke-linejoin="round" />
                </svg>
              </span>
              <h3>正在分析视频画面</h3>
              <p>服务正在抽帧并逐段调用视觉模型，完成后会自动展示报告。</p>
              <div class="loading-file">
                <span>{{ selectedFile?.name }}</span>
                <strong>已等待 {{ elapsedLabel }}</strong>
              </div>
              <ol class="analysis-steps">
                <li>上传视频</li>
                <li>抽帧与模型分析</li>
                <li>汇总检测报告</li>
              </ol>
            </div>

            <div v-else-if="!report" class="empty-state">
              <span class="empty-visual" aria-hidden="true">
                <svg viewBox="0 0 64 64" fill="none" stroke="currentColor" stroke-width="1.4">
                  <rect x="9" y="13" width="46" height="36" rx="7" />
                  <path d="m27 24 13 8-13 8V24Z" stroke-linejoin="round" />
                  <path d="M18 5v4m28-4v4M18 53v4m28-4v4" stroke-linecap="round" />
                </svg>
              </span>
              <h3>{{ sourceMode === 'camera' ? '摄像头分段结果将在这里持续更新' : '检测结果将在这里呈现' }}</h3>
              <p>{{ sourceMode === 'camera' ? '授权并开始检测后，每个时间窗口完成分析就会展示结果；失败或跳过的窗口会明确标记。' : '选择视频并设置目标行为后，点击“开始检测”。你可以查看命中时间段、模型证据以及每个分段的详细结果。' }}</p>
              <ul>
                <li>
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m5 12 4 4L19 6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                  命中时间段与置信度
                </li>
                <li>
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m5 12 4 4L19 6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                  逐段画面证据与失败详情
                </li>
                <li>
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m5 12 4 4L19 6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                  完整 JSON 报告下载
                </li>
              </ul>
            </div>

            <DetectionResult v-else :report="report" />
          </div>
        </section>
      </div>
      </template>
    </main>

    <footer class="site-footer">
      <span>抽帧分析不等同于连续视频审核，结果仅作辅助参考。</span>
      <span>上传文件与临时帧将在请求结束后清理</span>
    </footer>
    </div>
  </div>
</template>
