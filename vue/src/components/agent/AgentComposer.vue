<template>
  <div class="agent-composer-container">
    <div class="agent-composer-inner">
      <!-- 快捷追问条（会话中可快速点击继续提问） -->
      <div v-if="showQuickPrompts && quickPrompts && quickPrompts.length" class="agent-composer__quick-bar">
        <div class="quick-bar-label">
          <el-icon class="quick-bar-icon"><MagicStick /></el-icon>
          <span>推荐追问</span>
        </div>
        <div ref="quickBarRef" class="quick-bar-scroll">
          <button
            v-for="(p, i) in quickPrompts"
            :key="i"
            type="button"
            class="quick-prompt-pill"
            :disabled="loading || disabled"
            @click="onQuickClick(p)"
          >
            {{ p }}
          </button>
        </div>
      </div>

      <!-- 输入框主体 -->
      <div class="agent-composer-box" :class="{ 'is-focused': isFocused, 'is-disabled': disabled }">
        <textarea
          ref="textareaRef"
          v-model="text"
          class="agent-composer__textarea"
          :rows="2"
          :maxlength="maxLength"
          :disabled="disabled"
          :placeholder="placeholder"
          @focus="isFocused = true"
          @blur="isFocused = false"
          @keydown="onKeydown"
          @input="adjustHeight"
        ></textarea>

        <div class="agent-composer__footer">
          <div class="agent-composer__hints">
            <span class="agent-composer__kbd-hint">
              <kbd class="kbd-tag">Enter</kbd> 发送
              <span class="hint-dot">·</span>
              <kbd class="kbd-tag">Shift + Enter</kbd> 换行
            </span>
            <span class="agent-composer__count" :class="{ 'is-limit': text.length >= maxLength }">
              {{ text.length }} / {{ maxLength }}
            </span>
          </div>

          <div class="agent-composer__actions">
            <el-button
              v-if="text.length > 0"
              link
              size="small"
              class="clear-text-btn"
              :disabled="loading || disabled"
              @click="clearText"
            >
              清空
            </el-button>

            <MagnetButton :strength="0.2">
              <el-button
                ref="sendBtnRef"
                type="primary"
                class="agent-composer__send-btn"
                :class="{ 'can-send': canSend && !loading }"
                :disabled="disabled || !canSend"
                :loading="loading"
                @click="onSend"
              >
                <template #icon>
                  <el-icon v-if="!loading"><Promotion /></el-icon>
                </template>
                <span>{{ loading ? '分析中...' : '发送' }}</span>
              </el-button>
            </MagnetButton>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, nextTick } from 'vue'
import { Promotion, MagicStick } from '@element-plus/icons-vue'
import { gsap } from 'gsap'
import MagnetButton from '@/components/react-bits/MagnetButton.vue'

const props = defineProps({
  loading: {
    type: Boolean,
    default: false
  },
  disabled: {
    type: Boolean,
    default: false
  },
  maxLength: {
    type: Number,
    default: 2000
  },
  placeholder: {
    type: String,
    default: '输入你的经营分析问题，例如：分析上月各场馆利用率、各业务收入构成... (Enter 发送)'
  },
  quickPrompts: {
    type: Array,
    default: () => []
  },
  showQuickPrompts: {
    type: Boolean,
    default: true
  }
})

const emit = defineEmits(['send'])

const text = ref('')
const isFocused = ref(false)
const textareaRef = ref(null)
const quickBarRef = ref(null)
const sendBtnRef = ref(null)

const canSend = computed(() => text.value.trim().length > 0 && !props.loading)

function adjustHeight() {
  const el = textareaRef.value
  if (!el) return
  el.style.height = 'auto'
  const newHeight = Math.min(Math.max(el.scrollHeight, 52), 160)
  el.style.height = `${newHeight}px`
}

function clearText() {
  text.value = ''
  nextTick(() => {
    adjustHeight()
  })
}

function animateQuickPills() {
  if (!quickBarRef.value) return
  const pills = quickBarRef.value.querySelectorAll('.quick-prompt-pill')
  if (pills && pills.length) {
    gsap.fromTo(
      pills,
      { y: 8, opacity: 0 },
      { y: 0, opacity: 1, duration: 0.35, stagger: 0.04, ease: 'power2.out' }
    )
  }
}

function onSend() {
  const value = text.value.trim()
  if (!value || props.loading || props.disabled) return

  // 发送按钮轻微弹跳反馈
  if (sendBtnRef.value?.$el) {
    gsap.fromTo(
      sendBtnRef.value.$el,
      { scale: 0.9 },
      { scale: 1, duration: 0.3, ease: 'back.out(2)' }
    )
  }

  emit('send', value)
  text.value = ''
  nextTick(() => {
    adjustHeight()
  })
}

function onQuickClick(promptText) {
  if (props.loading || props.disabled) return
  emit('send', promptText)
}

function onKeydown(event) {
  // Enter 发送；Shift+Enter 换行
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    onSend()
  }
}

watch(
  () => props.quickPrompts,
  () => {
    nextTick(() => {
      animateQuickPills()
    })
  }
)

onMounted(() => {
  nextTick(() => {
    animateQuickPills()
  })
})

/** 供父组件在快捷提问时填充并直接发送。 */
function submitText(value) {
  const v = String(value || '').trim()
  if (!v || props.loading || props.disabled) return
  emit('send', v.slice(0, props.maxLength))
}

defineExpose({ submitText })
</script>

<style scoped>
.agent-composer-container {
  width: 100%;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.8) 0%, #ffffff 100%);
  border-top: 1px solid rgba(226, 232, 240, 0.8);
  padding: 12px 20px 16px;
  backdrop-filter: blur(8px);
}

.agent-composer-inner {
  max-width: 960px;
  margin: 0 auto;
}

/* 推荐追问栏 */
.agent-composer__quick-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
  overflow: hidden;
}

.quick-bar-label {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
  color: #64748b;
  white-space: nowrap;
  flex-shrink: 0;
}

.quick-bar-icon {
  color: #2563eb;
  font-size: 13px;
}

.quick-bar-scroll {
  display: flex;
  align-items: center;
  gap: 8px;
  overflow-x: auto;
  scrollbar-width: none;
  padding: 2px 0;
}

.quick-bar-scroll::-webkit-scrollbar {
  display: none;
}

.quick-prompt-pill {
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  color: #475569;
  font-size: 12px;
  padding: 4px 12px;
  border-radius: 99px;
  cursor: pointer;
  white-space: nowrap;
  transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
  outline: none;
  flex-shrink: 0;
}

.quick-prompt-pill:hover:not(:disabled) {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #2563eb;
  transform: translateY(-1px);
  box-shadow: 0 2px 6px rgba(37, 99, 235, 0.1);
}

.quick-prompt-pill:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* 输入框外壳 */
.agent-composer-box {
  border: 1.5px solid #e2e8f0;
  border-radius: 14px;
  background: #ffffff;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.03);
  padding: 10px 14px 10px;
  transition: all 0.25s cubic-bezier(0.4, 0, 0.2, 1);
}

.agent-composer-box.is-focused {
  border-color: #3b82f6;
  box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.12), 0 4px 14px rgba(0, 0, 0, 0.05);
}

.agent-composer-box.is-disabled {
  background: #f8fafc;
  border-color: #e2e8f0;
}

.agent-composer__textarea {
  width: 100%;
  min-height: 52px;
  max-height: 160px;
  border: none;
  outline: none;
  resize: none;
  font-family: inherit;
  font-size: 14px;
  line-height: 1.6;
  color: #1e293b;
  background: transparent;
  padding: 2px 0 6px;
  box-sizing: border-box;
}

.agent-composer__textarea::placeholder {
  color: #94a3b8;
  font-size: 13.5px;
}

.agent-composer__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 6px;
  border-top: 1px solid #f1f5f9;
}

.agent-composer__hints {
  display: flex;
  align-items: center;
  gap: 12px;
}

.agent-composer__kbd-hint {
  font-size: 11.5px;
  color: #94a3b8;
  display: flex;
  align-items: center;
  gap: 4px;
}

.kbd-tag {
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  border-radius: 4px;
  padding: 1px 5px;
  font-size: 10.5px;
  font-family: inherit;
  color: #475569;
}

.hint-dot {
  color: #cbd5e1;
}

.agent-composer__count {
  font-size: 11.5px;
  color: #94a3b8;
}

.agent-composer__count.is-limit {
  color: #ef4444;
  font-weight: 600;
}

.agent-composer__actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.clear-text-btn {
  color: #94a3b8;
  font-size: 12px;
  padding: 0 4px;
}

.clear-text-btn:hover {
  color: #ef4444;
}

.agent-composer__send-btn {
  border-radius: 99px;
  padding: 7px 18px;
  font-size: 13.5px;
  font-weight: 500;
  background: #cbd5e1;
  border: none;
  color: #ffffff;
  transition: all 0.25s ease;
}

.agent-composer__send-btn.can-send {
  background: linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%);
  box-shadow: 0 3px 10px rgba(37, 99, 235, 0.25);
}

.agent-composer__send-btn.can-send:hover {
  transform: translateY(-1px);
  box-shadow: 0 5px 14px rgba(37, 99, 235, 0.35);
}

.agent-composer__send-btn.can-send:active {
  transform: translateY(0);
}
</style>
