<script setup>
import { inject, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import BehaviorForm from './BehaviorForm.vue'
import {
  copyBehavior, createBehavior, deleteBehavior, disableBehavior, enableBehavior,
  listBehaviors, updateBehavior,
} from '../api/timeline'

const emit = defineEmits(['back', 'changed'])
const behaviors = ref([])
const loading = ref(true)
const saving = ref(false)
const editing = ref(null)
const formOpen = ref(false)
const errorMessage = ref('')
const formError = ref('')
const successMessage = ref('')
const changingStatusIds = reactive(new Set())
let previouslyFocused = null
const setModalOpen = inject('setModalOpen', () => {})
watch(formOpen, (open) => setModalOpen(open), { immediate: true })

function friendlyError(error) {
  return error instanceof TypeError ? '无法连接检测服务，请稍后重试。' : error.message
}

function ruleSummary(behavior) {
  if (behavior.kind === 'continuous') return `中断桥接 ${behavior.merge_gap_seconds} 秒`
  return `${behavior.pair_window_seconds} 秒成对 · ${behavior.group_gap_seconds} 秒归并`
}

async function load() {
  loading.value = true
  errorMessage.value = ''
  try {
    behaviors.value = await listBehaviors(true)
  } catch (error) {
    errorMessage.value = friendlyError(error)
  } finally {
    loading.value = false
  }
}

async function openForm(behavior = null) {
  previouslyFocused = document.activeElement
  editing.value = behavior
  formError.value = ''
  errorMessage.value = ''
  successMessage.value = ''
  formOpen.value = true
  await nextTick()
  document.querySelector('#behavior-name')?.focus()
}

function closeForm() {
  if (saving.value) return
  formOpen.value = false
  editing.value = null
  formError.value = ''
  previouslyFocused?.focus()
}

async function save(payload) {
  if (saving.value) return
  saving.value = true
  formError.value = ''
  try {
    const saved = editing.value
      ? await updateBehavior(editing.value.id, payload)
      : await createBehavior(payload)
    const wasEditing = Boolean(editing.value)
    const index = behaviors.value.findIndex((item) => item.id === saved.id)
    if (index >= 0) behaviors.value.splice(index, 1, saved)
    else behaviors.value.push(saved)
    saving.value = false
    closeForm()
    successMessage.value = wasEditing ? '行为已更新，新会话将使用新版本。' : '行为已创建。'
    emit('changed', saved)
  } catch (error) {
    formError.value = friendlyError(error)
  } finally {
    saving.value = false
  }
}

async function copy(behavior) {
  errorMessage.value = ''
  try {
    const copied = await copyBehavior(behavior.id)
    behaviors.value.push(copied)
    successMessage.value = '已复制行为。'
    emit('changed', copied)
  } catch (error) {
    errorMessage.value = friendlyError(error)
  }
}

async function disable(behavior) {
  if (changingStatusIds.has(behavior.id)) return
  changingStatusIds.add(behavior.id)
  errorMessage.value = ''
  try {
    const updated = await disableBehavior(behavior.id)
    const index = behaviors.value.findIndex((item) => item.id === behavior.id)
    if (index >= 0) behaviors.value.splice(index, 1, updated)
    successMessage.value = '已停用；历史会话不受影响。'
    emit('changed', updated)
  } catch (error) {
    errorMessage.value = friendlyError(error)
  } finally {
    changingStatusIds.delete(behavior.id)
  }
}

async function enable(behavior) {
  if (changingStatusIds.has(behavior.id)) return
  changingStatusIds.add(behavior.id)
  errorMessage.value = ''
  try {
    const updated = await enableBehavior(behavior.id)
    const index = behaviors.value.findIndex((item) => item.id === behavior.id)
    if (index >= 0) behaviors.value.splice(index, 1, updated)
    successMessage.value = '已启用；可用于新会话。'
    emit('changed', updated)
  } catch (error) {
    errorMessage.value = friendlyError(error)
  } finally {
    changingStatusIds.delete(behavior.id)
  }
}

async function remove(behavior) {
  if (!window.confirm(`确定删除“${behavior.name}”吗？已有历史的行为不能删除。`)) return
  errorMessage.value = ''
  try {
    await deleteBehavior(behavior.id)
    behaviors.value = behaviors.value.filter((item) => item.id !== behavior.id)
    successMessage.value = '行为已删除。'
    emit('changed', behavior)
  } catch (error) {
    errorMessage.value = error.message?.includes('已有历史') ? '已有历史，只能停用' : friendlyError(error)
  }
}

function handleKeydown(event) {
  if (!formOpen.value) return
  if (event.key === 'Escape') {
    closeForm()
    return
  }
  if (event.key !== 'Tab') return
  const dialog = document.querySelector('.behavior-management-page [role="dialog"]')
  const focusable = [...(dialog?.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])') || [])]
  if (!focusable.length) return
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  const active = document.activeElement
  if (event.shiftKey && (active === first || !dialog.contains(active))) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && (active === last || !dialog.contains(active))) {
    event.preventDefault()
    first.focus()
  }
}

onMounted(() => {
  load()
  window.addEventListener('keydown', handleKeydown)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  setModalOpen(false)
})
</script>

<template>
  <div class="behavior-management-page">
    <section class="page-intro" aria-labelledby="behavior-page-title">
      <div>
        <p class="eyebrow">CUSTOM BEHAVIORS</p>
        <h1 id="behavior-page-title">自定义行为</h1>
      </div>
      <p>告诉模型哪些画面算目标行为。修改只影响新会话，已有报告仍保留当时的规则。</p>
    </section>

    <section class="panel behavior-management-panel">
      <div class="panel-header">
        <div class="behavior-list-heading">
          <h2>行为列表</h2>
          <span class="panel-caption">{{ behaviors.length }} 个行为</span>
        </div>
        <button id="add-behavior" class="ui-button ui-button-primary" type="button" @click="openForm()">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M12 5v14M5 12h14" stroke-linecap="round" /></svg>
          新增行为
        </button>
      </div>
      <div class="panel-body">
        <button type="button" class="behavior-back ui-button ui-button-ghost ui-button-small" @click="emit('back')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m15 6-6 6 6 6" stroke-linecap="round" stroke-linejoin="round" /></svg>
          返回检测
        </button>
        <div v-if="loading" class="behavior-loading" role="status">正在读取行为…</div>
        <template v-else>
          <div v-if="errorMessage" class="form-error" role="alert">{{ errorMessage }}</div>
          <div v-if="successMessage" class="form-success" role="status">{{ successMessage }}</div>
          <p v-if="!behaviors.length" class="behavior-empty">还没有行为，请先新增一个。</p>
          <div v-if="behaviors.length" class="behavior-table-wrap">
            <table class="behavior-table">
              <caption>自定义行为列表</caption>
              <thead>
                <tr><th scope="col">名称</th><th scope="col">类型</th><th scope="col">判断依据</th><th scope="col">状态</th><th scope="col">版本</th><th scope="col">操作</th></tr>
              </thead>
              <tbody>
                <tr v-for="behavior in behaviors" :key="behavior.id" :data-behavior-id="behavior.id">
                  <td data-label="名称"><strong>{{ behavior.name }}</strong></td>
                  <td data-label="类型">
                    <span class="behavior-kind-badge status-pill is-muted" :class="`kind-${behavior.kind}`">
                      {{ behavior.kind === 'continuous' ? '持续行为' : '短时事件' }}
                    </span>
                  </td>
                  <td data-label="判断依据" class="behavior-rule" :title="`${behavior.evidence_prompt}${behavior.exclusions ? `；不算：${behavior.exclusions}` : ''}`">
                    <span>{{ behavior.evidence_prompt }}</span>
                    <small v-if="behavior.exclusions">不算：{{ behavior.exclusions }}</small>
                    <small class="behavior-rule-summary">{{ ruleSummary(behavior) }}</small>
                  </td>
                  <td data-label="状态" class="behavior-statuses">
                    <span v-if="behavior.default_selected" class="behavior-tag status-pill is-success">✓ 默认选中</span>
                    <span v-if="behavior.validation_status === 'unverified'" class="behavior-tag status-pill is-warning">? 未验证</span>
                    <span v-if="!behavior.enabled" class="behavior-tag behavior-tag-disabled status-pill is-muted">⊘ 已停用</span>
                    <span v-else class="behavior-tag status-pill is-success">● 已启用</span>
                  </td>
                  <td data-label="版本"><span class="behavior-version">版本 {{ behavior.version }}</span></td>
                  <td data-label="操作">
                    <div class="behavior-row-actions">
                      <button type="button" class="ui-button ui-button-secondary ui-button-small" :disabled="changingStatusIds.has(behavior.id)" :aria-label="`编辑${behavior.name}`" @click="openForm(behavior)">编辑</button>
                      <button type="button" class="ui-button ui-button-ghost ui-button-small" :disabled="changingStatusIds.has(behavior.id)" :aria-label="`复制${behavior.name}`" @click="copy(behavior)">复制</button>
                      <button
                        type="button"
                        class="ui-button ui-button-secondary ui-button-small"
                        :aria-disabled="changingStatusIds.has(behavior.id)"
                        :aria-label="`${behavior.enabled ? '停用' : '启用'}${behavior.name}`"
                        @click="behavior.enabled ? disable(behavior) : enable(behavior)"
                      >{{ behavior.enabled ? '停用' : '启用' }}</button>
                      <button type="button" class="ui-button ui-button-danger ui-button-small" :disabled="changingStatusIds.has(behavior.id)" :aria-label="`删除${behavior.name}`" @click="remove(behavior)">删除</button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </div>
    </section>

    <div v-if="formOpen" class="modal-backdrop behavior-modal" @click.self="closeForm">
      <section class="configuration-modal behavior-dialog" role="dialog" aria-modal="true" aria-labelledby="behavior-form-title">
        <div class="behavior-dialog-header">
          <p class="eyebrow">BEHAVIOR RULE</p>
          <h2 id="behavior-form-title">{{ editing ? '编辑行为' : '新增行为' }}</h2>
          <p>用清楚、可观察的画面描述定义行为，保存后应用于新会话。</p>
        </div>
        <BehaviorForm :behavior="editing" :saving="saving" :error="formError" @submit="save" @cancel="closeForm" />
      </section>
    </div>
  </div>
</template>
