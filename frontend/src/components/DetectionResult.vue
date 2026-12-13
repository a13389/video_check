<script setup>
import { computed } from 'vue'

const props = defineProps({
  report: {
    type: Object,
    required: true,
  },
})

const segments = computed(() => props.report.all_segments ?? [])
const hits = computed(() => props.report.hits ?? [])
const errorCount = computed(
  () => segments.value.filter((item) => item.confidence === 'error').length,
)
const allFailed = computed(
  () => segments.value.length > 0 && errorCount.value === segments.value.length,
)
const conclusionTitle = computed(() => {
  if (hits.value.length) return `检出 ${hits.value.length} 个相关片段`
  if (allFailed.value) return '全部分段分析失败，无法判断是否检出'
  if (errorCount.value) return '未在成功分析的分段中检出目标行为'
  return '未检出目标行为'
})
const warningText = computed(() => {
  if (allFailed.value) {
    return '所有分段均分析失败，无法判断是否检出目标行为。请查看下方失败详情后重试。'
  }
  return `${errorCount.value} 个分段分析失败。“未检出”不代表这些分段已确认安全，请查看下方失败详情。`
})
const rawJson = computed(() => JSON.stringify(props.report, null, 2))

const confidenceLabels = {
  high: '高置信度',
  medium: '中置信度',
  low: '低置信度',
  error: '调用失败',
}

function formatTime(value) {
  const totalSeconds = Math.max(0, Math.round(Number(value) || 0))
  const hours = Math.floor(totalSeconds / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const seconds = totalSeconds % 60
  if (hours > 0) {
    return [hours, minutes, seconds].map((part) => String(part).padStart(2, '0')).join(':')
  }
  return [minutes, seconds].map((part) => String(part).padStart(2, '0')).join(':')
}

function statusLabel(segment) {
  if (segment.confidence === 'error') return '分析失败'
  return segment.found === true ? '检出行为' : '未检出'
}
</script>

<template>
  <div class="result-content">
    <div class="conclusion" :class="hits.length ? 'conclusion-hit' : 'conclusion-clear'">
      <span class="conclusion-icon" aria-hidden="true">
        <svg v-if="hits.length" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
          <circle cx="12" cy="12" r="9" />
          <path d="m8 12 2.5 2.5L16 9" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
        <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
          <circle cx="12" cy="12" r="9" />
          <path d="M8 12h8" stroke-linecap="round" />
        </svg>
      </span>
      <div>
        <h3>{{ conclusionTitle }}</h3>
        <p>{{ report.behavior }} · {{ report.video }}</p>
      </div>
    </div>

    <div v-if="errorCount" class="result-warning" role="alert">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
        <path d="M12 8v5m0 3.5v.1" stroke-linecap="round" />
        <path d="M10.3 3.9 2.8 17a2 2 0 0 0 1.7 3h15a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z" stroke-linejoin="round" />
      </svg>
      <p>{{ warningText }}</p>
    </div>

    <dl class="summary-grid" aria-label="检测摘要">
      <div class="stat-tile">
        <dt>分析分段</dt>
        <dd>{{ report.total_segments ?? segments.length }}</dd>
      </div>
      <div class="stat-tile">
        <dt>命中片段</dt>
        <dd>{{ hits.length }}</dd>
      </div>
      <div class="stat-tile">
        <dt>失败分段</dt>
        <dd>{{ errorCount }}</dd>
      </div>
    </dl>

    <div class="report-meta">
      <span>{{ report.provider }}</span>
      <span aria-hidden="true">·</span>
      <span>{{ report.model }}</span>
    </div>

    <section v-if="hits.length" class="hit-section" aria-labelledby="hit-title">
      <div class="section-heading">
        <h3 id="hit-title">命中时间段</h3>
        <span>{{ hits.length }} 段</span>
      </div>
      <div class="hit-list">
        <article v-for="hit in hits" :key="`${hit.start}-${hit.end}`" class="hit-card">
          <div class="hit-time">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <circle cx="12" cy="12" r="9" />
              <path d="M12 7v5l3 2" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            <strong>{{ formatTime(hit.start) }} – {{ formatTime(hit.end) }}</strong>
          </div>
          <span class="confidence">{{ confidenceLabels[hit.confidence] ?? hit.confidence ?? '未标注' }}</span>
          <p>{{ hit.evidence || '模型未提供画面证据。' }}</p>
        </article>
      </div>
    </section>

    <section class="segments-section" aria-labelledby="segments-title">
      <div class="section-heading">
        <h3 id="segments-title">逐段结果</h3>
        <span>{{ segments.length }} 段</span>
      </div>
      <div v-if="segments.length" class="table-scroll">
        <table>
          <thead>
            <tr>
              <th scope="col">时间段</th>
              <th scope="col">结果</th>
              <th scope="col">置信度</th>
              <th scope="col">画面证据 / 错误详情</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="segment in segments" :key="`${segment.start}-${segment.end}`">
              <td class="time-cell">{{ formatTime(segment.start) }} – {{ formatTime(segment.end) }}</td>
              <td>
                <span class="segment-status" :class="segment.confidence === 'error' ? 'status-error' : segment.found === true ? 'status-found' : 'status-clear'">
                  <svg v-if="segment.confidence === 'error'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                    <circle cx="12" cy="12" r="9" /><path d="m9 9 6 6m0-6-6 6" stroke-linecap="round" />
                  </svg>
                  <svg v-else-if="segment.found === true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                    <circle cx="12" cy="12" r="9" /><path d="m8 12 2.5 2.5L16 9" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                  <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                    <circle cx="12" cy="12" r="9" /><path d="M8 12h8" stroke-linecap="round" />
                  </svg>
                  {{ statusLabel(segment) }}
                </span>
              </td>
              <td>{{ confidenceLabels[segment.confidence] ?? segment.confidence ?? '—' }}</td>
              <td class="evidence-cell">{{ segment.evidence || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="no-segments">视频未生成可分析的分段。</p>
    </section>

    <details class="raw-report">
      <summary>
        <span>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="m8 9-3 3 3 3m8-6 3 3-3 3m-3-9-2 12" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          查看原始 JSON
        </span>
        <svg class="summary-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
          <path d="m8 10 4 4 4-4" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </summary>
      <pre>{{ rawJson }}</pre>
    </details>
  </div>
</template>
