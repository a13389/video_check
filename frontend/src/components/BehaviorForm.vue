<script setup>
import { reactive, ref, watch } from 'vue'

const props = defineProps({
  behavior: { type: Object, default: null },
  saving: { type: Boolean, default: false },
  error: { type: String, default: '' },
})
const emit = defineEmits(['submit', 'cancel'])

const form = reactive({})
const localError = ref('')
const rulesOpen = ref(false)

watch(() => props.behavior, (behavior) => {
  Object.assign(form, {
    name: behavior?.name || '',
    kind: behavior?.kind || 'continuous',
    evidence_prompt: behavior?.evidence_prompt || '',
    exclusions: behavior?.exclusions || '',
    enabled: behavior?.enabled ?? true,
    include_daily_summary: behavior?.include_daily_summary ?? true,
    merge_gap_seconds: behavior?.merge_gap_seconds ?? 30,
    pair_window_seconds: behavior?.pair_window_seconds ?? 60,
    group_gap_seconds: behavior?.group_gap_seconds ?? 120,
    segment_seconds: behavior?.sampling_policy?.segment_seconds ?? 15,
    fps: behavior?.sampling_policy?.fps ?? 1,
    max_segment_seconds: behavior?.sampling_policy?.max_segment_seconds ?? 600,
    display_label: behavior?.display_label || '',
  })
  rulesOpen.value = Boolean(behavior) && (
    Number(form.merge_gap_seconds) !== 30
    || Number(form.pair_window_seconds) !== 60
    || Number(form.group_gap_seconds) !== 120
    || Number(form.segment_seconds) !== 15
    || Number(form.fps) !== 1
    || Number(form.max_segment_seconds) !== 600
  )
  localError.value = ''
}, { immediate: true })

watch(() => form.kind, (kind) => {
  if (kind === 'open_catchall' && !String(form.display_label ?? '').trim()) {
    form.display_label = '其他'
  }
})

function validate() {
  if (!form.name.trim()) return '请填写行为名称。'
  if (!form.evidence_prompt.trim()) return '请填写判断依据。'
  const limits = [
    ['merge_gap_seconds', 0, 300, '桥接间隔'],
    ['pair_window_seconds', 1, 600, '成对时间窗'],
    ['group_gap_seconds', 1, 1800, '归并间隔'],
  ]
  for (const [field, minimum, maximum, label] of limits) {
    const value = Number(form[field])
    if (!Number.isFinite(value) || value < minimum || value > maximum) {
      return `${label}必须在 ${minimum}～${maximum} 秒之间。`
    }
  }
  const segment = Number(form.segment_seconds)
  if (!Number.isFinite(segment) || segment <= 0) return '分段秒数必须是大于 0 的数值。'
  const fps = Number(form.fps)
  if (!Number.isFinite(fps) || fps <= 0) return 'FPS 必须是大于 0 的数值。'
  if (form.kind === 'continuous') {
    const maxSegment = Number(form.max_segment_seconds)
    if (!Number.isFinite(maxSegment) || maxSegment <= 0) return '最大分段必须是大于 0 的数值。'
    if (maxSegment < segment) return '最大分段不能小于分段。'
  }
  return ''
}

function submit() {
  localError.value = validate()
  if (localError.value) return
  const segment = Number(form.segment_seconds)
  emit('submit', {
    name: form.name.trim(), kind: form.kind,
    evidence_prompt: form.evidence_prompt.trim(), exclusions: form.exclusions.trim(),
    enabled: form.enabled, include_daily_summary: form.include_daily_summary,
    merge_gap_seconds: Number(form.merge_gap_seconds),
    pair_window_seconds: Number(form.pair_window_seconds),
    group_gap_seconds: Number(form.group_gap_seconds),
    sampling_policy: {
      segment_seconds: segment,
      fps: Number(form.fps),
      max_segment_seconds: form.kind === 'continuous' ? Number(form.max_segment_seconds) : segment,
    },
    display_label: form.display_label.trim() || (form.kind === 'open_catchall' ? '其他' : ''),
  })
}
</script>

<template>
  <form class="behavior-form" @submit.prevent="submit">
    <div v-if="localError || error" class="form-error" role="alert">{{ localError || error }}</div>
    <div class="behavior-form-grid">
      <section class="behavior-form-section behavior-form-wide">
        <h3 class="behavior-form-section-title">基本定义</h3>
        <div class="behavior-form-section-grid">
          <div class="field-group">
            <label for="behavior-name">行为名称</label>
            <input id="behavior-name" v-model="form.name" maxlength="50" autocomplete="off" />
          </div>
          <div class="field-group">
            <label for="behavior-kind">行为类型</label>
            <select id="behavior-kind" v-model="form.kind">
              <option value="continuous">持续行为（如写作业）</option>
              <option value="instant">短时事件（如物品送达）</option>
              <option value="open_catchall">未列出的活动（自动描述）</option>
            </select>
          </div>
          <div v-if="form.kind !== 'open_catchall'" class="field-group">
            <label for="behavior-display-label">展示标签</label>
            <input id="behavior-display-label" v-model="form.display_label" maxlength="100" autocomplete="off" />
            <p class="field-help">时间线中展示的短名称；留空时使用行为名称。</p>
          </div>
        </div>
      </section>
      <section class="behavior-form-section behavior-form-wide">
        <h3 class="behavior-form-section-title">模型判断</h3>
        <div class="behavior-form-section-grid">
          <div class="field-group behavior-form-wide">
            <label for="behavior-evidence">判断依据</label>
            <textarea id="behavior-evidence" v-model="form.evidence_prompt" maxlength="1000" rows="4" />
            <p class="field-help">{{ form.kind === 'open_catchall' ? '指导模型描述未列出活动；时间线使用模型返回的活动描述。' : '描述画面中能直接看到的动作和物品。' }}</p>
          </div>
          <div class="field-group behavior-form-wide">
            <label for="behavior-exclusions">哪些情况不算</label>
            <textarea id="behavior-exclusions" v-model="form.exclusions" maxlength="1000" rows="3" />
          </div>
        </div>
      </section>
      <details
        class="behavior-form-section behavior-form-wide behavior-rules"
        :open="rulesOpen"
        @toggle="rulesOpen = $event.target.open"
      >
        <summary tabindex="0">
          <span class="behavior-form-section-title">事件规则（高级）</span>
          <small>按需调整，保留默认值即可</small>
        </summary>
        <div v-if="rulesOpen" class="behavior-rules-content behavior-form-section-grid">
          <div v-if="form.kind !== 'instant'" class="field-group">
            <label for="behavior-merge-gap">{{ form.kind === 'open_catchall' ? '相同描述允许合并的中断秒数' : '允许中断后合并的秒数' }}</label>
            <input id="behavior-merge-gap" v-model="form.merge_gap_seconds" type="number" min="0" max="300" />
            <p class="field-help">{{ form.kind === 'open_catchall' ? '仅合并归一化后完全相同的开放描述，默认 30 秒。' : '默认 30 秒，范围 0～300 秒。' }}</p>
          </div>
          <template v-else>
            <div class="field-group">
              <label for="behavior-pair-window">两个中等置信度结果成事件的秒数</label>
              <input id="behavior-pair-window" v-model="form.pair_window_seconds" type="number" min="1" max="600" />
              <p class="field-help">默认 60 秒，范围 1～600 秒。</p>
            </div>
            <div class="field-group">
              <label for="behavior-group-gap">相近事件归并的秒数</label>
              <input id="behavior-group-gap" v-model="form.group_gap_seconds" type="number" min="1" max="1800" />
              <p class="field-help">默认 120 秒，范围 1～1800 秒。</p>
            </div>
          </template>
          <p class="behavior-form-wide behavior-sampling-title">采样策略</p>
          <div class="field-group">
            <label for="behavior-segment">分段（秒）</label>
            <input id="behavior-segment" v-model="form.segment_seconds" type="number" min="0.1" step="0.1" />
            <p class="field-help">默认 15 秒，需大于 0。</p>
          </div>
          <div class="field-group">
            <label for="behavior-fps">FPS</label>
            <input id="behavior-fps" v-model="form.fps" type="number" min="0.1" step="0.1" />
            <p class="field-help">默认 1，需大于 0。</p>
          </div>
          <div v-if="form.kind === 'continuous'" class="field-group">
            <label for="behavior-max-segment">最大分段（秒）</label>
            <input id="behavior-max-segment" v-model="form.max_segment_seconds" type="number" min="0.1" step="0.1" />
            <p class="field-help">不得小于分段；其他类型固定与分段相同。</p>
          </div>
        </div>
      </details>
      <section class="behavior-form-section behavior-form-wide">
        <h3 class="behavior-form-section-title">使用与汇总</h3>
        <div class="behavior-form-options behavior-form-wide">
          <label><input v-model="form.enabled" type="checkbox" /> 允许用于新会话</label>
          <label><input v-model="form.include_daily_summary" type="checkbox" /> 计入每日汇总</label>
        </div>
      </section>
    </div>
    <div class="behavior-form-actions">
      <button type="button" class="ui-button ui-button-secondary" :disabled="saving" @click="emit('cancel')">取消</button>
      <button type="submit" class="ui-button ui-button-primary" :disabled="saving">{{ saving ? '保存中…' : '保存行为' }}</button>
    </div>
  </form>
</template>

<style scoped>
.behavior-sampling-title {
  margin: 0;
  font-weight: 600;
}
</style>
