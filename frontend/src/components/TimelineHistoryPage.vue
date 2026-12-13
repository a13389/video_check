<script setup>
import { computed, onMounted, ref } from 'vue'
import {
  deleteAllTimelineSessions, deleteTimelineEvent, deleteTimelineSession,
  exportTimelineSession, getDailySummary, getTimelinePreferences,
  getTimelineSession, listTimelineSessions, updateTimelinePreferences,
} from '../api/timeline'
import TimelineView from './TimelineView.vue'

const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const date = ref('')
const selected = ref(null)
const preferences = ref({ retention_days: 30, evidence_limit_gib: 2 })
const daily = ref(null)
const loading = ref(false)
const message = ref('')
const warning = ref('')
const errorMessage = ref('')
const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai'
const dailyRows = computed(() => {
  const names = Object.fromEntries(items.value.flatMap(
    (session) => session.behaviors.map((behavior) => [behavior.id, behavior.name]),
  ))
  return Object.entries(daily.value || {}).map(([id, values]) => ({
    id, name: names[id] || id, ...values,
  }))
})

function statusLabel(status) {
  return { completed: '正常完成', interrupted: '异常中断', running: '进行中', stopping: '收尾中' }[status] || status
}

function sourceLabel(source) {
  if (source === 'rtsp_camera' || source === 'daily_rtsp_camera') return 'RTSP 摄像头'
  return { browser_camera: '浏览器摄像头', daily_job: '上传视频' }[source] || '—'
}

function formatDateTime(value) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const parts = new Intl.DateTimeFormat('zh-CN', {
    timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).formatToParts(date)
  const get = (type) => parts.find((part) => part.type === type)?.value || ''
  return `${get('year')}-${get('month')}-${get('day')} ${get('hour')}:${get('minute')}:${get('second')}`
}

function unknownRatio(session) {
  if (!session.observations?.length) return 0
  const unknown = session.observations.filter((item) => ['error', 'skipped', 'missing'].includes(item.status)).length
  return Math.round(unknown / session.observations.length * 100)
}

async function load() {
  loading.value = true
  errorMessage.value = ''
  try {
    const payload = await listTimelineSessions({ date: date.value, page: page.value, pageSize, timezone })
    items.value = payload.items
    total.value = payload.total
    if (date.value) daily.value = await getDailySummary(date.value, timezone)
    else daily.value = null
  } catch (error) {
    errorMessage.value = error.message
  } finally {
    loading.value = false
  }
}

async function open(session) {
  errorMessage.value = ''
  try {
    selected.value = await getTimelineSession(session.id)
  } catch (error) {
    errorMessage.value = error.message
  }
}

async function remove(session) {
  if (!window.confirm(`确定删除 ${session.started_at} 的会话及其中事件和截图吗？`)) return
  message.value = ''
  warning.value = ''
  try {
    const result = await deleteTimelineSession(session.id)
    if (selected.value?.id === session.id) selected.value = null
    if (result.pending_file_deletions) {
      warning.value = `记录已删除，但有 ${result.pending_file_deletions} 个文件待清理，系统将自动重试。`
    } else message.value = '会话记录已删除。'
    await load()
  } catch (error) {
    errorMessage.value = error.message
  }
}

async function removeEvent(event) {
  if (!selected.value || !window.confirm('确定删除此事件及关联截图吗？')) return
  try {
    const result = await deleteTimelineEvent(event.event_id)
    selected.value = await getTimelineSession(selected.value.id)
    warning.value = result.pending_file_deletions ? `有 ${result.pending_file_deletions} 个文件待清理。` : ''
  } catch (error) {
    errorMessage.value = error.message
  }
}

async function savePreferences() {
  errorMessage.value = ''
  try {
    preferences.value = await updateTimelinePreferences({
      retention_days: Number(preferences.value.retention_days),
      evidence_limit_gib: Number(preferences.value.evidence_limit_gib),
    })
    message.value = '保留设置已保存。'
  } catch (error) {
    errorMessage.value = error.message
  }
}

async function clearAll() {
  if (!window.confirm('此操作会删除全部时间线会话、事件和截图，确定继续吗？')) return
  message.value = ''
  warning.value = ''
  try {
    const result = await deleteAllTimelineSessions()
    selected.value = null
    if (result.pending_file_deletions) warning.value = `数据库记录已清空，${result.pending_file_deletions} 个文件待清理。`
    else message.value = '历史记录已清空。'
    await load()
  } catch (error) {
    errorMessage.value = error.message
  }
}

onMounted(async () => {
  await Promise.all([
    load(),
    getTimelinePreferences().then((payload) => { preferences.value = payload }).catch((error) => { errorMessage.value = error.message }),
  ])
})
</script>

<template>
  <div class="timeline-history-page">
    <section class="page-intro">
      <div><p class="eyebrow">TIMELINE HISTORY</p><h1>历史时间线</h1></div>
      <p>按日期查看会话，核对截图并导出报告。失败或跳过的时间会单独标明。</p>
    </section>
    <div class="history-page-content">
    <section class="panel history-panel">
      <div class="panel-body">
        <div class="history-toolbar" aria-label="历史查询工具">
          <div class="history-query-field">
            <label for="history-date">按日期筛选</label>
            <input id="history-date" v-model="date" type="date" />
          </div>
          <button type="button" class="ui-button ui-button-primary" @click="page = 1; load()">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m15.5 15.5 4 4" stroke-linecap="round" /></svg>
            查询
          </button>
        </div>
        <section v-if="daily" class="daily-summary" aria-labelledby="daily-summary-title">
          <div class="daily-summary-heading">
            <h2 id="daily-summary-title">{{ date }} 当日汇总</h2>
            <span>按查询时区统计</span>
          </div>
          <p v-if="!dailyRows.length">当日没有可汇总的行为记录。</p>
          <div v-else class="daily-summary-list">
            <div v-for="row in dailyRows" :key="row.id" class="daily-summary-row">
              <strong>{{ row.name }}</strong>
              <span>事件 {{ row.event_count }} 次</span>
              <span>有效 {{ row.effective_seconds }} 秒</span>
              <span>未知 {{ row.unknown_seconds }} 秒</span>
            </div>
          </div>
        </section>
        <div v-if="errorMessage" class="form-error" role="alert">{{ errorMessage }}</div>
        <div v-if="warning" class="storage-warning" role="alert">{{ warning }}</div>
        <div v-if="message" class="form-success" role="status">{{ message }}</div>
        <div class="history-results-heading">
          <div>
            <h2>会话记录</h2>
            <p>共 {{ total }} 条历史记录</p>
          </div>
          <span>{{ date || '全部日期' }}</span>
        </div>
        <div v-if="loading" class="history-loading" role="status">正在读取历史…</div>
        <div v-if="items.length" class="history-table-wrap">
          <table class="history-table">
            <caption>历史检测会话</caption>
            <thead>
              <tr><th scope="col">开始时间</th><th scope="col">来源</th><th scope="col">行为</th><th scope="col">状态</th><th scope="col">未知比例</th><th scope="col">操作</th></tr>
            </thead>
            <tbody>
              <tr v-for="session in items" :key="session.id" :data-session-id="session.id">
                <td data-label="开始时间"><time :datetime="session.started_at">{{ formatDateTime(session.started_at) }}</time></td>
                <td data-label="来源"><span class="history-source status-pill is-muted">{{ sourceLabel(session.source) }}</span></td>
                <td data-label="行为" class="history-behaviors" :title="session.behaviors.map((item) => item.name).join('、')">{{ session.behaviors.map((item) => item.name).join('、') }}</td>
                <td data-label="状态"><span class="history-status status-pill" :class="session.status === 'completed' ? 'is-success' : session.status === 'interrupted' ? 'is-danger' : 'is-warning'">{{ session.status === 'completed' ? '✓' : session.status === 'interrupted' ? '!' : '●' }} {{ statusLabel(session.status) }}</span></td>
                <td data-label="未知比例"><span class="history-unknown">▥ 未知 {{ unknownRatio(session) }}%</span></td>
                <td data-label="操作">
                  <div class="history-row-actions">
                    <button type="button" class="ui-button ui-button-secondary ui-button-small" :aria-label="`查看 ${session.started_at} 的会话`" @click="open(session)">查看</button>
                    <button type="button" class="ui-button ui-button-danger ui-button-small" :aria-label="`删除 ${session.started_at} 的会话`" @click="remove(session)">删除</button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="!loading && !items.length" class="history-empty">该日期没有历史会话。</p>
        <nav class="history-pagination" aria-label="历史分页">
          <button type="button" class="ui-button ui-button-secondary ui-button-small" :disabled="page <= 1" @click="page -= 1; load()">上一页</button>
          <span>第 {{ page }} 页 / 共 {{ total }} 条</span>
          <button type="button" class="ui-button ui-button-secondary ui-button-small" :disabled="page * pageSize >= total" @click="page += 1; load()">下一页</button>
        </nav>
      </div>
    </section>

    <section class="panel retention-panel">
      <div class="retention-intro">
        <h2>自动保留设置</h2>
        <p>控制历史记录与事件截图的本地保留策略，修改后立即生效。</p>
      </div>
      <div class="retention-fields">
        <div class="retention-field">
          <label for="retention-days">文字和截图保留</label>
          <select id="retention-days" v-model="preferences.retention_days">
            <option :value="7">7 天</option><option :value="30">30 天</option><option :value="90">90 天</option>
          </select>
        </div>
        <div class="retention-field">
          <label for="evidence-limit">截图上限（GiB）</label>
          <input id="evidence-limit" v-model.number="preferences.evidence_limit_gib" type="number" min="1" />
        </div>
        <button type="button" class="ui-button ui-button-primary" @click="savePreferences">保存保留设置</button>
      </div>
    </section>

    <section class="history-danger-zone" aria-labelledby="history-danger-title">
      <div><h2 id="history-danger-title">危险操作</h2><p>清空会删除全部会话、事件和截图，且不能撤销。</p></div>
      <button type="button" class="danger-button ui-button ui-button-danger" @click="clearAll">清空全部历史</button>
    </section>

    <section v-if="selected" class="panel history-detail">
      <div class="history-detail-header">
        <div><p class="eyebrow">SESSION DETAIL</p><h2>会话详情</h2></div>
        <span>核对事件后可导出所选会话</span>
      </div>
      <div class="history-export-actions">
        <a v-for="format in ['json', 'csv', 'zip']" :key="format" class="ui-button ui-button-secondary ui-button-small" :data-export="format" :href="exportTimelineSession(selected.id, format)" download>导出 {{ format.toUpperCase() }}</a>
      </div>
      <TimelineView :report="selected" :timezone="timezone" @delete-event="removeEvent" />
    </section>
    </div>
  </div>
</template>
