<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  event: { type: Object, required: true },
  evidence: { type: Array, default: () => [] },
  readonly: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'delete'])
const index = ref(0)
watch(() => props.event.event_id, () => { index.value = 0 })
const current = computed(() => props.evidence[index.value] || null)

function move(step) {
  if (!props.evidence.length) return
  index.value = (index.value + step + props.evidence.length) % props.evidence.length
}
</script>

<template>
  <section class="event-detail" aria-labelledby="event-detail-title">
    <div class="event-detail-header">
      <div>
        <p class="eyebrow">EVENT EVIDENCE</p>
        <h3 id="event-detail-title">事件详情</h3>
      </div>
      <button type="button" class="ui-button ui-button-ghost ui-button-small" aria-label="关闭详情" @click="emit('close')">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" stroke-linecap="round" /></svg>
        关闭
      </button>
    </div>
    <div class="event-detail-layout">
      <div class="evidence-column">
        <div v-if="current" class="evidence-viewer">
          <img
            :src="`/evidence/${current.id}`" :alt="`事件截图 ${index + 1}`"
            tabindex="0" @keydown.left.prevent="move(-1)" @keydown.right.prevent="move(1)"
          />
          <p>
            第 {{ index + 1 }} / {{ evidence.length }} 张 · 会话第 {{ current.captured_offset }} 秒 ·
            {{ current.time_precision === 'captured' ? '真实采集时间' : '估算时间' }}
          </p>
          <div class="evidence-controls">
            <button type="button" class="ui-button ui-button-secondary ui-button-small" :disabled="evidence.length < 2" @click="move(-1)">上一张</button>
            <button type="button" class="ui-button ui-button-secondary ui-button-small" :disabled="evidence.length < 2" @click="move(1)">下一张</button>
          </div>
        </div>
        <p v-else class="missing-evidence">没有可用截图。可能因截图配额、存储失败或保留期清理而未保存；文字结果仍可参考。</p>
      </div>
      <div class="event-detail-copy">
        <p class="event-detail-duration">覆盖 {{ event.coverage_seconds }} 秒 · 有效 {{ event.effective_seconds }} 秒</p>
        <div class="event-evidence-summary">
          <span>文字证据</span>
          <p>{{ event.evidence_summary || '模型未提供文字证据。' }}</p>
        </div>
        <p class="event-confidence">置信度：高 {{ event.confidence_summary?.high || 0 }} · 中 {{ event.confidence_summary?.medium || 0 }} · 低 {{ event.confidence_summary?.low || 0 }}</p>
        <p v-if="event.has_unknown_gap" class="event-unknown-note">此事件范围内存在结果未知的时间，有效时长不包含未知部分。</p>
      </div>
    </div>
    <button v-if="!readonly" class="danger-button ui-button ui-button-danger" type="button" @click="emit('delete', event)">删除此事件</button>
  </section>
</template>
