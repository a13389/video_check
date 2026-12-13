<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

const emit = defineEmits(['back', 'saved'])

const loading = ref(true)
const saving = ref(false)
const activatingId = ref(null)
const testingId = ref(null)
const testResults = ref({})
const showApiKey = ref(false)
const modalOpen = ref(false)
const editingId = ref(null)
const errorMessage = ref('')
const successMessage = ref('')
const activeSettings = ref({})
const configurations = ref([])
const modelInput = ref(null)
let previouslyFocused = null
const setModalOpen = inject('setModalOpen', () => {})
watch(modalOpen, (open) => setModalOpen(open), { immediate: true })

const form = reactive({
  provider: 'dashscope',
  model: '',
  apiKey: '',
  clearApiKey: false,
})

const providerNames = {
  dashscope: '阿里云 DashScope',
  gemini: 'Google Gemini',
}

const defaultModels = {
  dashscope: 'qwen3-vl-plus',
  gemini: 'gemini-flash-latest',
}

const isEditing = computed(() => editingId.value !== null)
const editingConfiguration = computed(
  () => configurations.value.find((item) => item.id === editingId.value) || null,
)
const hasSavedApiKey = computed(() => Boolean(editingConfiguration.value?.has_api_key))
const providerChanged = computed(
  () => Boolean(
    editingConfiguration.value && editingConfiguration.value.provider !== form.provider,
  ),
)
const apiKeyPlaceholder = computed(() => {
  if (providerChanged.value) return '更换服务商后请输入新 API Key'
  return hasSavedApiKey.value ? '留空保留已保存的密钥' : '请输入 API Key'
})
const currentApiKeyMasked = computed(
  () => editingConfiguration.value?.api_key_masked || '',
)

function providerName(provider) {
  return providerNames[provider] || provider
}

function resetCredentialFields() {
  form.apiKey = ''
  form.clearApiKey = false
  showApiKey.value = false
}

async function showModal() {
  previouslyFocused = document.activeElement
  errorMessage.value = ''
  successMessage.value = ''
  modalOpen.value = true
  await nextTick()
  modelInput.value?.focus()
}

function openAddModal() {
  editingId.value = null
  form.provider = activeSettings.value.provider || 'dashscope'
  form.model = defaultModels[form.provider] || ''
  resetCredentialFields()
  showModal()
}

function openEditModal(configuration) {
  editingId.value = configuration.id
  form.provider = configuration.provider
  form.model = configuration.model
  resetCredentialFields()
  showModal()
}

function closeModal() {
  modalOpen.value = false
  form.apiKey = ''
  errorMessage.value = ''
  previouslyFocused?.focus()
  previouslyFocused = null
}

function requestCloseModal() {
  if (!saving.value) closeModal()
}

function changeProvider() {
  form.model = defaultModels[form.provider] || ''
}

function applySettings(payload) {
  activeSettings.value = payload
  configurations.value = Array.isArray(payload.configurations)
    ? payload.configurations
    : []
  // 配置内容可能已变化，旧的测试结果不再可信。
  testResults.value = {}
}

function requestError(payload, status) {
  if (typeof payload?.detail === 'string') return payload.detail
  if (Array.isArray(payload?.detail)) {
    return `参数校验失败：${payload.detail.map((item) => item.msg).join('；')}`
  }
  return `配置请求失败（HTTP ${status}），请稍后重试。`
}

async function loadSettings() {
  loading.value = true
  errorMessage.value = ''
  try {
    const response = await fetch('/settings')
    const payload = await response.json().catch(() => null)
    if (!response.ok) throw new Error(requestError(payload, response.status))
    applySettings(payload)
  } catch (error) {
    errorMessage.value = error instanceof TypeError
      ? '无法连接检测服务，暂时无法读取模型配置。'
      : error.message
  } finally {
    loading.value = false
  }
}

async function saveSettings() {
  if (saving.value) return
  errorMessage.value = ''
  successMessage.value = ''
  if (!form.model.trim()) {
    errorMessage.value = '请填写模型名称。'
    return
  }
  if (providerChanged.value && !form.apiKey.trim() && !form.clearApiKey) {
    errorMessage.value = '更换服务商时必须填写新 API Key，或明确选择清除已保存的密钥。'
    return
  }

  saving.value = true
  try {
    const response = await fetch(
      isEditing.value
        ? `/settings/configurations/${editingId.value}`
        : '/settings/configurations',
      {
        method: isEditing.value ? 'PUT' : 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: form.provider,
          model: form.model.trim(),
          api_key: form.apiKey.trim() || null,
          clear_api_key: form.clearApiKey,
        }),
      },
    )
    const payload = await response.json().catch(() => null)
    if (!response.ok) throw new Error(requestError(payload, response.status))
    const message = `${isEditing.value ? '已更新' : '已添加'}并启用 ${providerName(form.provider)} / ${form.model.trim()}。`
    applySettings(payload)
    closeModal()
    successMessage.value = message
    emit('saved', payload)
  } catch (error) {
    errorMessage.value = error instanceof TypeError
      ? '无法连接检测服务，配置尚未保存。'
      : error.message
  } finally {
    saving.value = false
  }
}

async function activateConfiguration(configuration) {
  if (activatingId.value !== null || configuration.is_active) return
  errorMessage.value = ''
  successMessage.value = ''
  activatingId.value = configuration.id
  try {
    const response = await fetch(
      `/settings/configurations/${configuration.id}/activate`,
      { method: 'PUT' },
    )
    const payload = await response.json().catch(() => null)
    if (!response.ok) throw new Error(requestError(payload, response.status))
    applySettings(payload)
    successMessage.value = `已启用 ${providerName(configuration.provider)} / ${configuration.model}，后续网页检测将使用此配置。`
    emit('saved', payload)
  } catch (error) {
    errorMessage.value = error instanceof TypeError
      ? '无法连接检测服务，配置尚未启用。'
      : error.message
  } finally {
    activatingId.value = null
  }
}

async function testConfiguration(configuration) {
  if (testingId.value !== null) return
  errorMessage.value = ''
  successMessage.value = ''
  if (!configuration.has_api_key) {
    testResults.value[configuration.id] = {
      ok: false,
      message: '该配置尚未保存 API Key，请先编辑并保存密钥后再测试。',
    }
    return
  }
  delete testResults.value[configuration.id]
  testingId.value = configuration.id
  try {
    const response = await fetch(
      `/settings/configurations/${configuration.id}/test`,
      { method: 'POST' },
    )
    const payload = await response.json().catch(() => null)
    if (!response.ok) throw new Error(requestError(payload, response.status))
    testResults.value[configuration.id] = {
      ok: Boolean(payload?.ok),
      message: String(payload?.message || ''),
    }
  } catch (error) {
    testResults.value[configuration.id] = {
      ok: false,
      message: error instanceof TypeError
        ? '无法连接检测服务，测试未执行。'
        : error.message,
    }
  } finally {
    testingId.value = null
  }
}

function handleKeydown(event) {
  if (!modalOpen.value) return
  if (event.key === 'Escape') {
    requestCloseModal()
    return
  }
  if (event.key !== 'Tab') return
  const dialog = document.querySelector('.configuration-page [role="dialog"]')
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
  loadSettings()
  window.addEventListener('keydown', handleKeydown)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  setModalOpen(false)
})
</script>

<template>
  <div class="configuration-page">
    <section class="page-intro" aria-labelledby="configuration-title">
      <div>
        <p class="eyebrow">MODEL CONFIGURATION</p>
        <h1 id="configuration-title">模型服务配置</h1>
      </div>
      <p>集中管理服务商、模型名称与 API Key。全部配置保存在运行检测服务的本机 SQLite 数据库中。</p>
    </section>

    <section class="panel configuration-panel" aria-labelledby="configuration-panel-title">
      <div class="panel-header">
        <div>
          <span class="section-number">01</span>
          <h2 id="configuration-panel-title">已保存的模型配置</h2>
        </div>
        <span class="panel-caption">LOCAL SQLITE</span>
      </div>

      <div class="panel-body configuration-body">
        <div v-if="loading" class="configuration-loading" role="status">
          <span class="spinner" aria-hidden="true">◌</span>
          正在读取模型配置…
        </div>

        <div v-else>
          <div v-if="errorMessage && !modalOpen" class="form-error" role="alert">
            {{ errorMessage }}
          </div>
          <div v-if="successMessage" class="form-success" role="status">
            {{ successMessage }}
          </div>

          <div class="configuration-list-heading">
            <p>
              共 <strong>{{ configurations.length }}</strong> 条配置
              <span>同一服务商可保存多个模型</span>
            </p>
            <button
              id="add-configuration"
              class="add-configuration-button"
              type="button"
              @click="openAddModal"
            >
              <span aria-hidden="true">＋</span> 添加模型配置
            </button>
          </div>

          <div v-if="configurations.length" class="configuration-table-wrap">
            <table class="configuration-table">
              <thead>
                <tr>
                  <th scope="col">模型服务</th>
                  <th scope="col">模型名称</th>
                  <th scope="col">API Key</th>
                  <th scope="col">状态</th>
                  <th scope="col">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="configuration in configurations"
                  :key="configuration.id"
                  :class="{ 'is-active': configuration.is_active }"
                >
                  <td data-label="模型服务">
                    <strong>{{ providerName(configuration.provider) }}</strong>
                  </td>
                  <td data-label="模型名称">
                    <code class="model-name">{{ configuration.model }}</code>
                  </td>
                  <td data-label="API Key">
                    <code v-if="configuration.api_key_masked" class="masked-key">
                      {{ configuration.api_key_masked }}
                    </code>
                    <span v-else class="key-empty">尚未保存</span>
                  </td>
                  <td data-label="状态">
                    <span
                      class="configuration-status"
                      :class="configuration.is_active ? 'status-active' : 'status-inactive'"
                    >
                      {{ configuration.is_active ? '当前使用' : '未启用' }}
                    </span>
                  </td>
                  <td data-label="操作">
                    <div class="configuration-row-actions">
                      <button
                        type="button"
                        :disabled="activatingId !== null || testingId !== null"
                        @click="testConfiguration(configuration)"
                      >
                        {{ testingId === configuration.id ? '测试中…' : '测试' }}
                      </button>
                      <button
                        v-if="!configuration.is_active"
                        type="button"
                        :disabled="activatingId !== null || testingId === configuration.id"
                        @click="activateConfiguration(configuration)"
                      >
                        {{ activatingId === configuration.id ? '启用中…' : '启用' }}
                      </button>
                      <button
                        type="button"
                        :disabled="activatingId !== null || testingId === configuration.id"
                        @click="openEditModal(configuration)"
                      >
                        编辑
                      </button>
                      <p
                        v-if="testResults[configuration.id]"
                        class="configuration-test-result"
                        :class="testResults[configuration.id].ok ? 'test-result-ok' : 'test-result-failed'"
                        role="status"
                      >
                        {{ testResults[configuration.id].message }}
                      </p>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-else class="configuration-empty">
            <span class="configuration-empty-icon" aria-hidden="true">＋</span>
            <h3>还没有已保存的模型配置</h3>
            <p>点击“添加模型配置”，在弹窗中填写模型服务、模型名称和 API Key。</p>
          </div>

          <div class="configuration-footer">
            <button class="secondary-button" type="button" @click="emit('back')">
              返回视频检测
            </button>
            <p>启用后的配置无需重启服务，会在下一次检测请求中生效。</p>
          </div>
        </div>
      </div>
    </section>

    <div v-if="modalOpen" class="modal-backdrop" @click.self="requestCloseModal">
      <section
        class="configuration-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="configuration-modal-title"
      >
        <div class="modal-header">
          <div>
            <p class="eyebrow">{{ isEditing ? 'EDIT CONFIGURATION' : 'NEW CONFIGURATION' }}</p>
            <h2 id="configuration-modal-title">{{ isEditing ? '编辑模型配置' : '添加模型配置' }}</h2>
          </div>
          <button
            class="modal-close"
            type="button"
            aria-label="关闭弹窗"
            :disabled="saving"
            @click="requestCloseModal"
          >
            ×
          </button>
        </div>

        <form autocomplete="off" @submit.prevent="saveSettings">
          <fieldset class="form-fields" :disabled="saving">
            <div class="field-group">
              <label for="configured-provider">模型服务 <span aria-hidden="true">*</span></label>
              <select id="configured-provider" v-model="form.provider" @change="changeProvider">
                <option value="dashscope">阿里云 DashScope</option>
                <option value="gemini">Google Gemini</option>
              </select>
            </div>

            <div class="field-group">
              <label for="configured-model">模型名称 <span aria-hidden="true">*</span></label>
              <input
                id="configured-model"
                ref="modelInput"
                v-model="form.model"
                type="text"
                required
                maxlength="200"
                :placeholder="defaultModels[form.provider]"
                autocomplete="off"
              />
              <p class="field-help">填写服务商支持的视觉模型完整名称，例如 qwen3-vl-plus。</p>
            </div>

            <div class="field-group">
              <div class="field-label-row">
                <label for="configured-api-key">API Key</label>
                <span v-if="hasSavedApiKey" class="credential-status">
                  <span aria-hidden="true">●</span> 已保存
                </span>
              </div>
              <div class="secret-input">
                <input
                  id="configured-api-key"
                  v-model="form.apiKey"
                  :type="showApiKey ? 'text' : 'password'"
                  maxlength="2000"
                  :disabled="form.clearApiKey"
                  :placeholder="apiKeyPlaceholder"
                  autocomplete="new-password"
                  spellcheck="false"
                />
                <button
                  type="button"
                  :disabled="form.clearApiKey"
                  :aria-label="showApiKey ? '隐藏 API Key' : '显示 API Key'"
                  @click="showApiKey = !showApiKey"
                >
                  {{ showApiKey ? '隐藏' : '显示' }}
                </button>
              </div>
              <p class="field-help">密钥仅提交至本机检测服务并写入 SQLite，列表和接口均不会返回密钥原文。</p>
              <p v-if="currentApiKeyMasked" class="saved-key-preview">
                当前已保存：<code>{{ currentApiKeyMasked }}</code>（仅显示部分字符）
              </p>
              <label v-if="hasSavedApiKey" class="checkbox-row">
                <input v-model="form.clearApiKey" type="checkbox" @change="form.apiKey = ''" />
                清除此配置已保存的 API Key
              </label>
            </div>
          </fieldset>

          <div v-if="errorMessage" class="form-error" role="alert">{{ errorMessage }}</div>

          <div class="modal-actions">
            <button class="secondary-button" type="button" :disabled="saving" @click="requestCloseModal">
              取消
            </button>
            <button class="submit-button" type="submit" :disabled="saving">
              {{ saving ? '正在保存…' : isEditing ? '保存并启用' : '添加并启用' }}
            </button>
          </div>
        </form>
      </section>
    </div>
  </div>
</template>
