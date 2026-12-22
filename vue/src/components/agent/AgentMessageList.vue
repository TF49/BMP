<template>
  <div ref="scrollRef" class="agent-msg-list">
    <ClickSpark spark-color="#3b82f6" :spark-count="6" :spark-radius="18">
      <div class="agent-msg-list__inner">
        <div
          v-for="msg in messages"
          :key="msg.id"
          class="agent-msg"
          :class="msg.role === 'user' ? 'agent-msg--user' : 'agent-msg--agent'"
        >
          <!-- 头像 -->
          <div class="agent-msg__avatar-wrap">
            <!-- 用户头像 -->
            <template v-if="msg.role === 'user'">
              <el-avatar
                v-if="userAvatarUrl"
                :size="36"
                :src="userAvatarUrl"
                class="user-avatar-img"
              />
              <div v-else class="agent-avatar agent-avatar--user">
                <el-icon><UserFilled /></el-icon>
              </div>
            </template>

            <!-- Agent 头像带磁吸回弹微动效 -->
            <MagnetButton v-else :strength="0.25">
              <div class="agent-avatar agent-avatar--bot">
                <el-icon><MagicStick /></el-icon>
              </div>
            </MagnetButton>
          </div>

          <!-- 消息内容体 -->
          <div class="agent-msg__content-wrap">
            <!-- 发送者信息栏 -->
            <div class="agent-msg__meta">
              <span class="agent-msg__name">
                {{ msg.role === 'user' ? '我' : (agentName || '经营分析助手') }}
              </span>
              <span v-if="msg.role !== 'user'" class="agent-msg__role-tag">
                {{ agentTag || '受控分析' }}
              </span>
            </div>

            <!-- 用户气泡 -->
            <div v-if="msg.role === 'user'" class="agent-msg__bubble agent-msg__bubble--user">
              <div class="agent-msg__text">{{ msg.content }}</div>
            </div>

            <!-- Agent 气泡 -->
            <template v-else>
              <!-- 异常/失败展示卡片 -->
              <div
                v-if="isErrorOrFailed(msg)"
                class="agent-msg__bubble agent-msg__bubble--error-card"
              >
                <div class="error-card__header">
                  <el-icon class="error-card__icon"><WarningFilled /></el-icon>
                  <span class="error-card__title">数据查询提示</span>
                </div>
                <div class="error-card__body">
                  {{ formatErrorMessage(msg.content) }}
                </div>

                <div class="error-card__footer">
                  <el-button
                    type="danger"
                    size="small"
                    class="retry-btn"
                    :disabled="loading"
                    @click="emit('retry', msg)"
                  >
                    <el-icon><RefreshRight /></el-icon>
                    <span>重新查询</span>
                  </el-button>
                </div>
              </div>

              <!-- 正常内容展示气泡 -->
              <div v-else class="agent-msg__bubble agent-msg__bubble--agent">
                <!-- 安全 Markdown 内容 -->
                <div class="agent-md" v-html="renderMarkdown(msg.content)"></div>

                <!-- 受控图表 -->
                <AgentChart
                  v-for="(chart, ci) in chartActions(msg)"
                  :key="`${msg.id}-chart-${ci}`"
                  :chart-data="chart.chart_data || chart.chartData"
                />

                <!-- 待确认动作 -->
                <AgentActionConfirm
                  v-for="action in confirmActions(msg)"
                  :key="`${msg.id}-action-${action.actionId || action.action_id}`"
                  :action="normalizeAction(action)"
                  :loading="pendingActionId === (action.actionId || action.action_id)"
                  :disabled="Boolean(msg.actionResolved)"
                  @confirm="(a) => emit('confirm', { message: msg, action: a })"
                  @reject="(a) => emit('reject', { message: msg, action: a })"
                />

                <!-- 引用来源 -->
                <div v-if="msg.references && msg.references.length" class="agent-msg__refs">
                  <div class="agent-msg__refs-title">
                    <el-icon><Document /></el-icon>
                    <span>参考数据来源 ({{ msg.references.length }})</span>
                  </div>
                  <div class="agent-msg__refs-list">
                    <div
                      v-for="(ref, ri) in msg.references"
                      :key="`${msg.id}-ref-${ri}`"
                      class="agent-msg__ref-pill"
                    >
                      <span class="agent-msg__ref-name">{{ refTitle(ref) }}</span>
                      <span v-if="ref.version" class="agent-msg__ref-meta">v{{ ref.version }}</span>
                      <span v-if="ref.updatedAt || ref.updated_at" class="agent-msg__ref-meta">
                        {{ ref.updatedAt || ref.updated_at }}
                      </span>
                    </div>
                  </div>
                </div>

                <!-- 气泡操作底栏 -->
                <div class="agent-msg__toolbar">
                  <button
                    type="button"
                    class="toolbar-action-btn"
                    title="复制回答内容"
                    @click="(e) => copyText(msg.content, '回答内容已复制', e)"
                  >
                    <el-icon><CopyDocument /></el-icon>
                    <span>复制</span>
                  </button>
                </div>
              </div>
            </template>
          </div>
        </div>

        <!-- 打字中 / 思考中占位 -->
        <div v-if="loading" class="agent-msg agent-msg--agent agent-msg--typing-row">
          <div class="agent-msg__avatar-wrap">
            <MagnetButton :strength="0.25">
              <div class="agent-avatar agent-avatar--bot">
                <el-icon><MagicStick /></el-icon>
              </div>
            </MagnetButton>
          </div>
          <div class="agent-msg__content-wrap">
            <div class="agent-msg__meta">
              <span class="agent-msg__name">{{ agentName || '经营分析助手' }}</span>
              <span class="agent-msg__role-tag">{{ agentTag || '受控分析' }}</span>
            </div>
            <div class="agent-msg__bubble agent-msg__bubble--typing">
              <div class="typing-dots">
                <span class="dot"></span>
                <span class="dot"></span>
                <span class="dot"></span>
              </div>
              <span class="typing-text">{{ loadingText || '正在思考并处理中...' }}</span>
            </div>
          </div>
        </div>
      </div>
    </ClickSpark>
  </div>
</template>

<script setup>
import { ref, computed, watch, nextTick } from 'vue'
import {
  MagicStick,
  UserFilled,
  WarningFilled,
  RefreshRight,
  CopyDocument,
  Document
} from '@element-plus/icons-vue'
import { gsap } from 'gsap'
import { ElMessage } from 'element-plus'
import AgentChart from './AgentChart.vue'
import AgentActionConfirm from './AgentActionConfirm.vue'
import MagnetButton from '@/components/react-bits/MagnetButton.vue'
import ClickSpark from '@/components/react-bits/ClickSpark.vue'
import { renderAgentMarkdown } from '@/utils/agentMarkdown'
import { getUserInfo, resolveAvatarUrl } from '@/utils/auth'

const props = defineProps({
  messages: {
    type: Array,
    default: () => []
  },
  loading: {
    type: Boolean,
    default: false
  },
  pendingActionId: {
    type: String,
    default: ''
  },
  agentName: {
    type: String,
    default: '经营分析助手'
  },
  agentTag: {
    type: String,
    default: '受控分析'
  },
  loadingText: {
    type: String,
    default: ''
  }
})

const emit = defineEmits(['confirm', 'reject', 'retry'])

const scrollRef = ref(null)

const userAvatarUrl = computed(() => {
  try {
    const user = getUserInfo()
    return user?.avatar ? resolveAvatarUrl(user.avatar) : ''
  } catch (e) {
    return ''
  }
})

function renderMarkdown(content) {
  return renderAgentMarkdown(content)
}

function chartActions(msg) {
  return (msg.actions || []).filter((a) => a && a.type === 'render_chart')
}

function confirmActions(msg) {
  if (!msg.requiresAction) return []
  return (msg.actions || []).filter((a) => a && a.type !== 'render_chart')
}

function normalizeAction(action) {
  return {
    ...action,
    actionId: action.actionId || action.action_id
  }
}

function refTitle(ref) {
  return ref.title || ref.name || ref.source || '未命名来源'
}

function isErrorOrFailed(msg) {
  if (msg.error) return true
  const str = String(msg.content || '')
  return str.startsWith('数据查询失败') || str.includes('temporarily unavailable')
}

function formatErrorMessage(content) {
  let text = String(content || '').replace(/^⚠️\s*/, '')
  if (text.includes('agent tool is temporarily unavailable')) {
    return '经营分析工具服务暂时不可用或正在重启中，受控统计接口未响应。请点击下方重试，或稍后查看数据看板。'
  }
  return text
}

async function copyText(text, successMsg = '已复制到剪贴板', event) {
  if (!text) return
  if (event && event.currentTarget) {
    gsap.fromTo(
      event.currentTarget,
      { scale: 0.85 },
      { scale: 1, duration: 0.3, ease: 'back.out(2)' }
    )
  }
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
    } else {
      const textArea = document.createElement('textarea')
      textArea.value = text
      textArea.style.position = 'fixed'
      textArea.style.left = '-999999px'
      document.body.appendChild(textArea)
      textArea.focus()
      textArea.select()
      document.execCommand('copy')
      textArea.remove()
    }
    ElMessage.success(successMsg)
  } catch (e) {
    ElMessage.warning('复制失败，请手动选取复制')
  }
}

async function scrollToBottom() {
  await nextTick()
  const el = scrollRef.value
  if (el) {
    el.scrollTo({
      top: el.scrollHeight,
      behavior: 'smooth'
    })
  }
}

watch(
  () => props.messages.length,
  async (newLen, oldLen) => {
    scrollToBottom()
    if (newLen > (oldLen || 0)) {
      await nextTick()
      const elList = scrollRef.value?.querySelectorAll('.agent-msg')
      if (elList && elList.length) {
        const lastEl = elList[elList.length - 1]
        const isUser = props.messages[newLen - 1]?.role === 'user'
        if (isUser) {
          gsap.fromTo(
            lastEl,
            { x: 30, opacity: 0, scale: 0.96 },
            { x: 0, opacity: 1, scale: 1, duration: 0.35, ease: 'back.out(1.2)' }
          )
        } else {
          gsap.fromTo(
            lastEl,
            { y: 20, opacity: 0, scale: 0.98 },
            { y: 0, opacity: 1, scale: 1, duration: 0.4, ease: 'power2.out' }
          )
        }
      }
    }
  }
)

watch(
  () => props.loading,
  (isLoading) => {
    scrollToBottom()
    if (isLoading) {
      nextTick(() => {
        const typingEl = scrollRef.value?.querySelector('.agent-msg--typing-row')
        if (typingEl) {
          gsap.fromTo(
            typingEl,
            { opacity: 0, y: 15 },
            { opacity: 1, y: 0, duration: 0.35, ease: 'power2.out' }
          )
        }
      })
    }
  }
)
</script>

<style scoped>
.agent-msg-list {
  flex: 1;
  overflow-y: auto;
  padding: 20px 24px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
}

.agent-msg-list__inner {
  max-width: 960px;
  width: 100%;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.agent-msg {
  display: flex;
  gap: 12px;
  width: 100%;
  will-change: transform, opacity;
}

.agent-msg--user {
  flex-direction: row-reverse;
}

.agent-msg--agent {
  flex-direction: row;
}

/* 头像外框 */
.agent-msg__avatar-wrap {
  flex-shrink: 0;
  margin-top: 2px;
}

.user-avatar-img {
  border: 1.5px solid #bfdbfe;
  box-shadow: 0 2px 6px rgba(37, 99, 235, 0.15);
}

.agent-avatar {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 18px;
  color: #ffffff;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.08);
}

.agent-avatar--user {
  background: linear-gradient(135deg, #3b82f6 0%, #1d4ed8 100%);
}

.agent-avatar--bot {
  background: linear-gradient(135deg, #2563eb 0%, #7c3aed 100%);
  box-shadow: 0 3px 10px rgba(124, 58, 237, 0.25);
}

/* 消息内容容器 */
.agent-msg__content-wrap {
  max-width: 82%;
  display: flex;
  flex-direction: column;
}

.agent-msg--user .agent-msg__content-wrap {
  align-items: flex-end;
}

.agent-msg--agent .agent-msg__content-wrap {
  align-items: flex-start;
}

/* 发送者名称与标签 */
.agent-msg__meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 5px;
  font-size: 12px;
  color: #64748b;
}

.agent-msg__name {
  font-weight: 600;
  color: #334155;
}

.agent-msg__role-tag {
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 99px;
  background: #eff6ff;
  color: #2563eb;
  font-weight: 500;
  border: 1px solid #dbeafe;
}

/* 气泡主体 */
.agent-msg__bubble {
  padding: 14px 18px;
  font-size: 14px;
  line-height: 1.65;
  word-break: break-word;
  position: relative;
  transition: box-shadow 0.2s ease;
}

/* 用户气泡 */
.agent-msg__bubble--user {
  background: linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%);
  color: #ffffff;
  border-radius: 16px 4px 16px 16px;
  box-shadow: 0 4px 14px rgba(37, 99, 235, 0.2);
}

.agent-msg__bubble--user .agent-msg__text {
  white-space: pre-wrap;
  letter-spacing: 0.2px;
}

/* Agent 气泡 */
.agent-msg__bubble--agent {
  background: #ffffff;
  color: #1e293b;
  border: 1px solid #e2e8f0;
  border-radius: 4px 16px 16px 16px;
  box-shadow: 0 3px 14px rgba(0, 0, 0, 0.04);
  width: 100%;
  box-sizing: border-box;
}

/* 错误与失败卡片气泡 */
.agent-msg__bubble--error-card {
  background: linear-gradient(180deg, #fffbeb 0%, #ffffff 100%);
  border: 1px solid #fde68a;
  border-radius: 4px 16px 16px 16px;
  box-shadow: 0 4px 14px rgba(245, 158, 11, 0.08);
  width: 100%;
}

.error-card__header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.error-card__icon {
  color: #d97706;
  font-size: 18px;
}

.error-card__title {
  font-size: 13.5px;
  font-weight: 600;
  color: #92400e;
}

.error-card__body {
  font-size: 13px;
  color: #4b5563;
  line-height: 1.6;
  margin-bottom: 12px;
}

.error-card__footer {
  display: flex;
  align-items: center;
  gap: 12px;
}

.retry-btn {
  border-radius: 6px;
}

/* 气泡底栏与操作工具 */
.agent-msg__toolbar {
  display: flex;
  align-items: center;
  justify-content: flex-start;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid #f1f5f9;
}

.toolbar-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  background: transparent;
  border: none;
  font-size: 12px;
  color: #94a3b8;
  cursor: pointer;
  padding: 3px 6px;
  border-radius: 4px;
  transition: all 0.2s ease;
}

.toolbar-action-btn:hover {
  background: #f1f5f9;
  color: #2563eb;
}

/* 引用数据源 */
.agent-msg__refs {
  margin-top: 14px;
  padding: 10px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}

.agent-msg__refs-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: #475569;
  margin-bottom: 6px;
}

.agent-msg__refs-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.agent-msg__ref-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  padding: 3px 8px;
  border-radius: 6px;
  font-size: 11.5px;
  color: #334155;
}

.agent-msg__ref-meta {
  color: #94a3b8;
  font-size: 11px;
}

/* 打字思考中动画 */
.agent-msg__bubble--typing {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 4px 16px 16px 16px;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 18px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.03);
}

.typing-dots {
  display: flex;
  align-items: center;
  gap: 4px;
}

.typing-dots .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #3b82f6;
  animation: agent-bounce 1.3s infinite ease-in-out;
}

.typing-dots .dot:nth-child(2) {
  animation-delay: 0.2s;
  background: #6366f1;
}

.typing-dots .dot:nth-child(3) {
  animation-delay: 0.4s;
  background: #8b5cf6;
}

.typing-text {
  font-size: 13px;
  color: #64748b;
  font-weight: 500;
}

@keyframes agent-bounce {
  0%, 80%, 100% {
    transform: scale(0.6);
    opacity: 0.4;
  }
  40% {
    transform: scale(1.1);
    opacity: 1;
  }
}
</style>

<style>
/* Markdown 渲染的全局样式 */
.agent-md {
  font-size: 14.5px;
  line-height: 1.7;
  color: #1e293b;
}

.agent-md .agent-md-h3 {
  font-size: 16px;
  font-weight: 600;
  color: #0f172a;
  margin: 14px 0 8px;
  padding-left: 8px;
  border-left: 3.5px solid #2563eb;
  line-height: 1.4;
}

.agent-md .agent-md-h4 {
  font-size: 14.5px;
  font-weight: 600;
  color: #1e293b;
  margin: 10px 0 6px;
}

.agent-md .agent-md-p {
  margin: 6px 0;
  word-break: break-word;
}

.agent-md .agent-md-ul {
  margin: 8px 0;
  padding-left: 20px;
}

.agent-md .agent-md-ul li {
  margin-bottom: 4px;
  position: relative;
}

.agent-md .agent-md-code {
  background: #f1f5f9;
  color: #0f172a;
  border: 1px solid #e2e8f0;
  border-radius: 4px;
  padding: 1px 6px;
  font-family: 'JetBrains Mono', 'Fira Code', 'Menlo', monospace;
  font-size: 12.5px;
}

/* 表格样式 */
.agent-md-table-wrap {
  width: 100%;
  overflow-x: auto;
  margin: 12px 0;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  background: #ffffff;
}

.agent-md-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  text-align: left;
}

.agent-md-table th,
.agent-md-table td {
  padding: 8px 12px;
  border-bottom: 1px solid #e2e8f0;
}

.agent-md-table th {
  background-color: #f8fafc;
  color: #334155;
  font-weight: 600;
  font-size: 12.5px;
  border-bottom: 2px solid #e2e8f0;
}

.agent-md-table tr:nth-child(even) td {
  background-color: #fafbfc;
}

.agent-md-table tr:hover td {
  background-color: #f1f5f9;
}
</style>
