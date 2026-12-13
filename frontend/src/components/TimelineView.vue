<script setup>
import { computed, ref, watch } from 'vue'
import EventDetail from './EventDetail.vue'

const props = defineProps({
  report: { type: Object, required: true },
  timezone: { type: String, default: 'Asia/Shanghai' },
  readonly: { type: Boolean, default: false },
})
const emit = defineEmits(['select-event', 'delete-event'])
const selectedEventId = ref(null)
const offsetFormatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })
watch(() => props.report.id, () => { selectedEventId.value = null })

const behaviorNames = computed(() => Object.fromEntries(
  (props.report.behaviors || []).map((behavior) => [behavior.id, behavior.name]),
))
const reviewRows = computed(() => {
  const events = (props.report.events || []).map((event) => ({
    ...event,
    reviewId: event.event_id,
    reviewType: event.record_type,
    behaviorName: behaviorNames.value[event.behavior_id] || event.behavior_id,
  }))
  const unknown = (props.report.unknown_intervals || []).map((interval) => ({
    ...interval,
    reviewId: `unknown-${interval.behavior_id}-${interval.start_offset}`,
    reviewType: 'unknown',
    behaviorName: behaviorNames.value[interval.behavior_id] || interval.behavior_id,
  }))
  return [...events, ...unknown].sort((left, right) => (
    left.start_offset - right.start_offset
    || left.behaviorName.localeCompare(right.behaviorName, 'zh-CN')
  ))
})
const failedObservations = computed(
  () => (props.report.observations || []).filter((item) => ['error', 'skipped', 'missing'].includes(item.status)),
)
const selectedEvent = computed(() => (props.report.events || []).find(
  (event) => event.event_id === selectedEventId.value,
) || null)
const selectedEvidence = computed(() => selectedEvent.value
  ? (props.report.evidence || []).filter((item) => item.event_id === selectedEvent.value.event_id)
  : [])

function localTime(value) {
  if (!value) return '—'
  const parts = new Intl.DateTimeFormat('zh-CN', {
    timeZone: props.timezone, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).formatToParts(new Date(value))
  const get = (type) => parts.find((part) => part.type === type)?.value || ''
  return `${get('year')}-${get('month')}-${get('day')} ${get('hour')}:${get('minute')}:${get('second')}`
}

function formatOffset(value) {
  return Number.isFinite(Number(value)) ? offsetFormatter.format(Number(value)) : '—'
}

function selectEvent(event) {
  selectedEventId.value = event.event_id
  emit('select-event', event)
}

function removeEvent(event) {
  emit('delete-event', event)
  if (selectedEventId.value === event.event_id) selectedEventId.value = null
}
</script>

<template>
  <section class="timeline-view" aria-label="行为事件审核列表">
    <p class="session-range">开始：{{ localTime(report.started_at) }} · 结束：{{ localTime(report.ended_at) }}</p>
    <div v-if="failedObservations.length" class="timeline-warning" role="status">
      有 {{ failedObservations.length }} 个窗口失败、跳过或未返回，这些时间没有有效结论。
      <span v-for="item in failedObservations" :key="item.window_id">{{ item.error_detail || item.assessments?.error || '未分析' }}</span>
    </div>

    <div class="timeline-review-heading">
      <div>
        <p class="eyebrow">EVENT REVIEW</p>
        <h3>事件审核</h3>
      </div>
      <span>{{ reviewRows.length }} 条记录</span>
    </div>

    <div v-if="reviewRows.length" class="review-table-wrap timeline-event-list">
      <table class="review-table">
        <caption>按开始时间排序的事件审核列表</caption>
        <thead>
          <tr><th scope="col">行为</th><th scope="col">时间</th><th scope="col">状态</th><th scope="col">覆盖 / 有效时长</th><th scope="col">操作</th></tr>
        </thead>
        <tbody>
          <tr
            v-for="row in reviewRows" :key="row.reviewId"
            class="review-row" :class="`review-${row.reviewType}`"
            :data-review-id="row.reviewId"
            :data-texture="row.reviewType === 'candidate' ? 'striped' : row.reviewType === 'unknown' ? 'crossed' : 'solid'"
          >
            <td data-label="行为"><strong>{{ row.behaviorName }}</strong></td>
            <td data-label="时间">
              <template v-if="row.reviewType === 'unknown'">会话第 {{ formatOffset(row.start_offset) }}～{{ formatOffset(row.end_offset) }} 秒</template>
              <template v-else>{{ localTime(row.start_at) }}<br class="review-time-break" />至 {{ localTime(row.end_at) }}</template>
            </td>
            <td data-label="状态">
              <span
                class="review-status status-pill"
                :class="row.reviewType === 'event' ? 'is-success' : row.reviewType === 'candidate' ? 'is-warning' : 'is-muted'"
              >
                {{ row.reviewType === 'event' ? '✓ 正式事件' : row.reviewType === 'candidate' ? '? 待确认' : '▥ 结果未知' }}
              </span>
              <small v-if="row.has_unknown_gap">存在未知缺口</small>
              <small v-if="row.reviewType === 'unknown'">{{ row.error_detail || '失败、跳过或未分析' }}，不计入有效时长</small>
            </td>
            <td data-label="覆盖 / 有效时长">
              <template v-if="row.reviewType === 'unknown'">—</template>
              <template v-else>覆盖 {{ row.coverage_seconds }} 秒 · 有效 {{ row.effective_seconds }} 秒</template>
            </td>
            <td data-label="操作">
              <button
                v-if="row.reviewType !== 'unknown'" type="button" class="review-open ui-button ui-button-secondary ui-button-small"
                :class="{ 'is-selected': selectedEventId === row.event_id }"
                :data-event-id="row.event_id" :aria-label="`查看${row.behaviorName}详情`"
                @click="selectEvent(row)"
              >{{ selectedEventId === row.event_id ? '正在查看' : '查看详情' }}</button>
              <span v-else>无需审核</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="!reviewRows.length && !failedObservations.length" class="timeline-empty">本次没有形成事件或待确认候选。</p>

    <EventDetail
      v-if="selectedEvent" :event="selectedEvent" :evidence="selectedEvidence" :readonly="readonly"
      @close="selectedEventId = null" @delete="removeEvent"
    />
  </section>
</template>
