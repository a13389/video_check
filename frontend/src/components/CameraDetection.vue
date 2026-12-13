<script setup>
import { computed } from 'vue'
import { useCameraCapture } from '../composables/useCameraCapture'

const props = defineProps({
  behavior: { type: String, required: true },
  segment: { type: Number, required: true },
  fps: { type: Number, required: true },
  workers: { type: Number, required: true },
})
const emit = defineEmits(['report', 'error', 'status-change'])
let activeId = null
let results = []
let provider = ''
let model = ''

function formatRange(result) {
  return `${Math.round(result.start)}-${Math.round(result.end)}s`
}

function emitReport(captureId) {
  if (captureId !== activeId || !results.length) return
  const allSegments = [...results].sort((left, right) => left.start - right.start)
  const hits = allSegments.filter((result) => result.found === true)
  emit('report', {
    video: '本机摄像头', behavior: props.behavior.trim(), provider: provider || '—', model: model || '—',
    total_segments: allSegments.length, hits,
    hit_time_ranges: hits.map(formatRange), all_segments: allSegments,
  })
}

function requestError(payload) {
  if (typeof payload?.detail === 'string') return payload.detail
  if (Array.isArray(payload?.detail)) return payload.detail.map((item) => item.msg).join('；')
  return '摄像头分段检测请求失败。'
}

const capture = useCameraCapture({
  getConfig: () => ({
    segment: props.segment, fps: props.fps, workers: props.workers,
  }),
  beforeCapture: ({ id }) => {
    activeId = id
    results = []
    provider = ''
    model = ''
  },
  submitWindow: async ({ captureId, start, end, frames, signal }) => {
    const body = new FormData()
    body.append('behavior', props.behavior.trim())
    body.append('start', String(start))
    body.append('end', String(end))
    frames.forEach((frame, index) => {
      body.append('frames', frame.blob, `frame_${String(index + 1).padStart(9, '0')}.jpg`)
    })
    try {
      const response = await fetch('/detect/camera/segment', { method: 'POST', body, signal })
      const payload = await response.json().catch(() => null)
      if (!response.ok) throw new Error(requestError(payload))
      if (!payload || !Array.isArray(payload.all_segments)) {
        throw new Error('服务返回了无法识别的摄像头分段报告。')
      }
      if (captureId !== activeId) return
      provider = payload.provider
      model = payload.model
      results.push(...payload.all_segments)
      emitReport(captureId)
    } catch (error) {
      if (captureId !== activeId || error?.name === 'AbortError') return
      results.push({
        start, end, found: false, confidence: 'error',
        evidence: `摄像头分段分析失败：${error?.message || '网络请求失败'}`,
      })
      emitReport(captureId)
    }
  },
  recordSkipped: ({ captureId, start, end }, _type, reason) => {
    if (captureId !== activeId) return
    results.push({ start, end, found: false, confidence: 'error', evidence: reason })
    emitReport(captureId)
  },
  onStatus: (status) => emit('status-change', status),
  onError: (error) => emit('error', typeof error === 'string' ? error : `摄像头抽帧失败：${error?.message || '未知错误'}`),
})

const videoElement = capture.videoElement
const status = capture.status
const statusTitle = computed(() => {
  if (status.starting) return '正在请求摄像头权限'
  if (status.running) return '摄像头检测中'
  if (status.pending) return '摄像头已停止，正在完成已提交分段'
  if (status.completed) return '摄像头检测已停止'
  return '等待启动摄像头'
})
const statusDetails = computed(() => {
  if (status.starting) return '请在浏览器权限提示中允许使用摄像头。'
  if (!status.running && !status.completed) return '开始后将按时间窗口抽帧分析，不采集音频。'
  const details = `已采集 ${status.captured} 帧 · 已生成 ${status.completed} 个分段结果 · 待分析 ${status.pending}`
  return status.skipped ? `${details} · 已跳过 ${status.skipped} 个窗口` : details
})

const start = capture.start
const stop = capture.stop
defineExpose({ start, stop })
</script>

<template>
  <div class="camera-source">
    <div class="camera-preview" :class="{ 'is-live': status.running }">
      <video ref="videoElement" v-show="status.running" autoplay muted playsinline aria-label="本机摄像头实时预览" />
      <div v-if="!status.running" class="camera-placeholder">
        <strong>{{ status.starting ? '等待摄像头授权' : '本机摄像头预览' }}</strong>
        <span>画面按窗口抽帧提交，不录制或上传音频</span>
      </div>
    </div>
    <div class="camera-status" :class="{ 'has-warning': status.skipped }" role="status" aria-live="polite">
      <span class="camera-status-dot" aria-hidden="true"></span>
      <div><strong>{{ statusTitle }}</strong><p>{{ statusDetails }}</p></div>
    </div>
    <p class="field-help">需要摄像头权限；非 localhost 部署必须使用 HTTPS。停止后立即释放设备，已提交分段会继续完成。</p>
  </div>
</template>
