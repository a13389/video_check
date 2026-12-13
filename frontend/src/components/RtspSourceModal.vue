<script setup>
import { inject, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { getRtspSource, testRtspSource, updateRtspSource } from '../api/timeline'

const props = defineProps({
  open: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'saved'])

const form = reactive({ url: '', username: '', password: '', note: '' })
const usernameMasked = ref('')
const hasPassword = ref(false)
const clearCredentials = ref(false)
const passwordMasked = ref('')
const saving = ref(false)
const testing = ref(false)
const localError = ref('')
const testResult = ref(null)
const dialog = ref(null)
let previouslyFocused = null
let openSeq = 0

const setModalOpen = inject('setModalOpen', () => {})

function friendlyError(error) {
  return error instanceof TypeError ? '无法连接检测服务，请稍后重试。' : error.message
}

function resetState() {
  form.url = ''
  form.username = ''
  form.password = ''
  form.note = ''
  usernameMasked.value = ''
  hasPassword.value = false
  clearCredentials.value = false
  passwordMasked.value = ''
  localError.value = ''
  testResult.value = null
}

async function loadSource() {
  const seq = ++openSeq
  try {
    const source = await getRtspSource()
    if (seq !== openSeq || !props.open) return
    form.url = source.url || ''
    form.note = source.note || ''
    usernameMasked.value = source.username_masked || ''
    hasPassword.value = Boolean(source.has_password)
    passwordMasked.value = source.password_masked || ''
  } catch (error) {
    if (seq !== openSeq || !props.open) return
    localError.value = friendlyError(error)
  }
}

watch(() => props.open, (open) => {
  setModalOpen(open)
  if (!open) {
    openSeq += 1
    previouslyFocused?.focus()
    previouslyFocused = null
    return
  }
  previouslyFocused = document.activeElement
  resetState()
  loadSource()
  nextTick(() => dialog.value?.querySelector('#rtsp-source-url')?.focus())
}, { immediate: true })

function requestClose() {
  if (saving.value) return
  emit('close')
}

function urlEmbedsUsername(url) {
  try {
    return Boolean(new URL(url).username)
  } catch {
    return false
  }
}

async function submit() {
  if (saving.value) return
  localError.value = ''
  testResult.value = null
  const url = form.url.trim()
  if (!url) {
    localError.value = '请填写 RTSP 地址。'
    return
  }
  const username = form.username.trim()
  // 接口的 username 是整体替换（null 即清空）且只返回打码值，弹窗无法“留空保持”；
  // 为避免静默清除，已保存用户名时留空保存会被拦截（URL 内嵌用户名除外）。
  if (!clearCredentials.value && !username && usernameMasked.value && !urlEmbedsUsername(url)) {
    localError.value = '请输入用户名；已保存的用户名不支持留空清除，也可以把用户名写进 RTSP 地址。'
    return
  }
  saving.value = true
  try {
    const payload = {
      url,
      username: clearCredentials.value ? null : (username || null),
      note: form.note.trim() || null,
    }
    if (clearCredentials.value) payload.password = ''
    else if (form.password !== '') payload.password = form.password
    const saved = await updateRtspSource(payload)
    saving.value = false
    emit('saved', saved)
    emit('close')
  } catch (error) {
    localError.value = friendlyError(error)
  } finally {
    saving.value = false
  }
}

async function runTest() {
  if (testing.value) return
  testing.value = true
  localError.value = ''
  testResult.value = null
  try {
    const result = await testRtspSource()
    testResult.value = { ok: Boolean(result.ok), message: result.message }
  } catch (error) {
    testResult.value = { ok: false, message: friendlyError(error) }
  } finally {
    testing.value = false
  }
}

function handleKeydown(event) {
  if (!props.open) return
  if (event.key === 'Escape') {
    requestClose()
    return
  }
  if (event.key !== 'Tab') return
  const focusable = [...(dialog.value?.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])') || [])]
  if (!focusable.length) return
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  const active = document.activeElement
  if (event.shiftKey && (active === first || !dialog.value.contains(active))) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && (active === last || !dialog.value.contains(active))) {
    event.preventDefault()
    first.focus()
  }
}

onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  setModalOpen(false)
})
</script>

<template>
  <div v-if="open" class="modal-backdrop behavior-modal" @click.self="requestClose">
    <section
      ref="dialog"
      class="configuration-modal behavior-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="rtsp-source-title"
    >
      <div class="behavior-dialog-header">
        <p class="eyebrow">RTSP SOURCE</p>
        <h2 id="rtsp-source-title">RTSP 摄像头配置</h2>
        <p>填写摄像头的拉流地址与凭据；保存后用于 RTSP 检测会话，接口只返回脱敏摘要。</p>
      </div>
      <form class="behavior-form" autocomplete="off" @submit.prevent="submit">
        <div v-if="localError" class="form-error" role="alert">{{ localError }}</div>
        <div class="field-group">
          <label for="rtsp-source-url">RTSP 地址 <span aria-hidden="true">*</span></label>
          <input
            id="rtsp-source-url"
            v-model="form.url"
            type="text"
            autocomplete="off"
            spellcheck="false"
            placeholder="rtsp://用户名:密码@主机:端口/路径"
          />
          <p class="field-help">支持 rtsp:// 与 rtsps://。也可以把用户名和密码写进地址（rtsp://用户名:密码@主机/路径），保存时自动分离到下方字段。</p>
        </div>
        <div class="field-group">
          <div class="field-label-row">
            <label for="rtsp-source-username">用户名</label>
            <span v-if="usernameMasked" class="credential-status"><span aria-hidden="true">●</span> 已保存</span>
          </div>
          <input
            id="rtsp-source-username"
            v-model="form.username"
            type="text"
            autocomplete="off"
            spellcheck="false"
            :disabled="clearCredentials"
            :placeholder="usernameMasked ? '请输入完整用户名' : '可选；无鉴权摄像头留空'"
          />
          <p v-if="usernameMasked" class="saved-key-preview">
            当前已保存：<code>{{ usernameMasked }}</code>（仅显示部分字符）。保存时请重新输入完整用户名，也可以把用户名写进 RTSP 地址。
          </p>
        </div>
        <div class="field-group">
          <label for="rtsp-source-password">密码</label>
          <input
            id="rtsp-source-password"
            v-model="form.password"
            type="password"
            autocomplete="new-password"
            spellcheck="false"
            :disabled="clearCredentials"
            :placeholder="hasPassword ? '已保存（留空保持不变）' : '可选；未设置密码时留空'"
          />
          <p v-if="hasPassword" class="saved-key-preview">
            当前已保存：<code>{{ passwordMasked }}</code>（仅显示部分字符）。
          </p>
        </div>
        <div v-if="usernameMasked || hasPassword" class="field-group">
          <label for="rtsp-source-clear-credentials">
            <input
              id="rtsp-source-clear-credentials"
              v-model="clearCredentials"
              type="checkbox"
              :disabled="saving"
            />
            清除已保存凭据
          </label>
          <p class="field-help">用于改为无鉴权摄像头；保存时会清空用户名和密码。请同时确保 RTSP 地址中不含 userinfo。</p>
        </div>
        <div class="field-group">
          <label for="rtsp-source-note">备注</label>
          <input
            id="rtsp-source-note"
            v-model="form.note"
            type="text"
            maxlength="200"
            autocomplete="off"
            placeholder="例如：客厅摄像头"
          />
        </div>
        <div
          v-if="testResult"
          :class="testResult.ok ? 'form-success' : 'form-error'"
          :role="testResult.ok ? 'status' : 'alert'"
        >{{ testResult.ok ? '连接正常' : '连接失败' }}：{{ testResult.message }}</div>
        <div class="behavior-form-actions">
          <button type="button" class="ui-button ui-button-secondary" :disabled="testing || saving" @click="runTest">{{ testing ? '测试中…' : '测试连接' }}</button>
          <button type="button" class="ui-button ui-button-secondary" :disabled="saving" @click="requestClose">取消</button>
          <button type="submit" class="ui-button ui-button-primary" :disabled="saving">{{ saving ? '保存中…' : '保存配置' }}</button>
        </div>
      </form>
    </section>
  </div>
</template>
