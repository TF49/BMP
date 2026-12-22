<template>
  <div class="agent-workspace">
    <!-- 顶部工作台导航栏 -->
    <div class="agent-workspace__header">
      <div class="agent-workspace__title-wrap">
        <MagnetButton :strength="0.25">
          <div class="agent-workspace__badge" :style="{ background: activeAgentConfig.badgeGradient || 'linear-gradient(135deg, #2563eb 0%, #7c3aed 100%)' }">
            <el-icon><component :is="activeAgentConfig.badgeIcon" /></el-icon>
          </div>
        </MagnetButton>
        <div class="agent-workspace__info">
          <div class="agent-workspace__title-row">
            <span class="agent-workspace__title">{{ activeAgentConfig.label }}</span>
            <span class="agent-workspace__version-tag">
              <ShinyText :text="activeAgentConfig.badgeText" :color="activeAgentConfig.badgeColor" shine-color="#ffffff" :speed="2.5" />
            </span>
          </div>
          <div class="agent-workspace__subtitle">
            <span class="status-pulse-dot"></span>
            <span>{{ activeAgentConfig.subtitle }}</span>
          </div>
        </div>
      </div>

      <!-- 助手类型切换 Tabs -->
      <div class="agent-workspace__tabs">
        <div
          v-for="tab in agentTabs"
          :key="tab.type"
          class="workspace-tab"
          :class="{ 'is-active': currentAgentType === tab.type }"
          @click="switchAgentTab(tab.type)"
        >
          <el-icon class="workspace-tab__icon"><component :is="tab.icon" /></el-icon>
          <span class="workspace-tab__label">{{ tab.label }}</span>
        </div>
      </div>

      <div class="agent-workspace__actions">
        <MagnetButton v-if="messages.length > 0" :strength="0.15">
          <el-button
            class="workspace-btn workspace-btn--ghost"
            :disabled="loading"
            @click="handleNewSession"
          >
            <el-icon><Plus /></el-icon>
            <span>新建会话</span>
          </el-button>
        </MagnetButton>
        <MagnetButton :strength="0.15">
          <el-button
            type="primary"
            class="workspace-btn workspace-btn--primary"
            @click="goDashboard"
          >
            <el-icon><Odometer /></el-icon>
            <span>返回数据看板</span>
          </el-button>
        </MagnetButton>
      </div>
    </div>

    <!-- 问答主体区域 -->
    <div class="agent-workspace__body">
      <!-- 首屏欢迎与分类推荐卡片 -->
      <div v-if="messages.length === 0" class="agent-workspace__welcome">
        <ClickSpark spark-color="#3b82f6" :spark-count="8" :spark-radius="22">
          <AuroraBackground>
            <div class="welcome-inner-container">
              <div class="welcome-hero">
                <MagnetButton :strength="0.3">
                  <div class="welcome-hero__icon-circle" :style="{ background: activeAgentConfig.badgeGradient || 'linear-gradient(135deg, #2563eb 0%, #7c3aed 100%)' }">
                    <el-icon><component :is="activeAgentConfig.badgeIcon" /></el-icon>
                    <div class="welcome-hero__glow"></div>
                  </div>
                </MagnetButton>
                <h2 class="welcome-hero__title">
                  您好，我是羽毛球馆
                  <DecryptedText :text="activeAgentConfig.welcomeHeroTitle" characters="0123456789ABCDEF!@#" :speed="35" />
                  👋
                </h2>
                <p class="welcome-hero__desc">
                  {{ activeAgentConfig.welcomeDesc }}
                </p>
              </div>

              <!-- 分类推荐问题网格（SpotlightCard 带聚光跟踪与微3D倾斜） -->
              <div class="welcome-cards-grid">
                <SpotlightCard
                  v-for="(cat, cIdx) in activeAgentConfig.promptCategories"
                  :key="`${currentAgentType}-${cIdx}`"
                  class="welcome-category-spotlight"
                  :spotlight-color="cat.spotlightColor"
                  :enable-tilt="true"
                >
                  <div class="welcome-category-card">
                    <div class="category-header">
                      <span class="category-icon-wrap" :style="{ color: cat.color, background: cat.bg }">
                        <el-icon><component :is="cat.icon" /></el-icon>
                      </span>
                      <span class="category-name">{{ cat.category }}</span>
                    </div>

                    <div class="category-items">
                      <div
                        v-for="(item, iIdx) in cat.items"
                        :key="iIdx"
                        class="category-item-btn"
                        :class="{ 'is-disabled': loading }"
                        @click="onQuickPrompt(item.prompt)"
                      >
                        <div class="item-main">
                          <div class="item-title">{{ item.title }}</div>
                          <div class="item-desc">{{ item.desc }}</div>
                        </div>
                        <el-icon class="item-arrow"><ArrowRight /></el-icon>
                      </div>
                    </div>
                  </div>
                </SpotlightCard>
              </div>

              <!-- 底部保障声明 -->
              <div class="welcome-footer-features">
                <div class="feature-badge">
                  <el-icon><Lock /></el-icon>
                  <span>受控统计接口 · 杜绝幻觉</span>
                </div>
                <div class="feature-divider">·</div>
                <div class="feature-badge">
                  <el-icon><DataLine /></el-icon>
                  <span>多维可视化图表 · 直观洞察</span>
                </div>
                <div class="feature-divider">·</div>
                <div class="feature-badge">
                  <el-icon><CircleCheckFilled /></el-icon>
                  <span>敏感写操作 · 需双重确认</span>
                </div>
              </div>
            </div>
          </AuroraBackground>
        </ClickSpark>
      </div>

      <!-- 消息列表流 -->
      <AgentMessageList
        v-else
        :messages="messages"
        :loading="loading"
        :pending-action-id="pendingActionId"
        :agent-name="activeAgentConfig.label"
        :agent-tag="activeAgentConfig.tag"
        :loading-text="activeAgentConfig.loadingText"
        @confirm="handleConfirmAction"
        @reject="handleRejectAction"
        @retry="handleRetry"
      />
    </div>

    <!-- 底部输入组件 -->
    <AgentComposer
      :loading="loading"
      :quick-prompts="activeAgentConfig.flatQuickPrompts"
      :show-quick-prompts="messages.length > 0"
      @send="handleSend"
    />
  </div>
</template>

<script setup>
import { ref, computed, onMounted, nextTick } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessageBox, ElMessage } from 'element-plus'
import {
  MagicStick,
  Odometer,
  Plus,
  ArrowRight,
  Lock,
  DataLine,
  CircleCheckFilled,
  TrendCharts,
  Grid,
  Money,
  Calendar,
  ChatDotRound
} from '@element-plus/icons-vue'
import { gsap } from 'gsap'
import AgentMessageList from '@/components/agent/AgentMessageList.vue'
import AgentComposer from '@/components/agent/AgentComposer.vue'
import SpotlightCard from '@/components/react-bits/SpotlightCard.vue'
import DecryptedText from '@/components/react-bits/DecryptedText.vue'
import ShinyText from '@/components/react-bits/ShinyText.vue'
import ClickSpark from '@/components/react-bits/ClickSpark.vue'
import AuroraBackground from '@/components/react-bits/AuroraBackground.vue'
import MagnetButton from '@/components/react-bits/MagnetButton.vue'
import {
  createAgentConversation,
  sendAgentMessage,
  confirmAgentAction,
  rejectAgentAction,
  deleteAgentConversation
} from '@/api/agent'

const router = useRouter()

const currentAgentType = ref('ANALYTICS')

const agentTabs = [
  {
    type: 'ANALYTICS',
    label: '经营分析助手',
    icon: TrendCharts,
    tag: '受控分析',
    badgeText: 'AI 决策引擎',
    badgeColor: '#4f46e5',
    badgeIcon: MagicStick,
    badgeGradient: 'linear-gradient(135deg, #2563eb 0%, #7c3aed 100%)',
    subtitle: '全馆受控统计驱动 · 真实指标分析 · 实时空闲场态监控',
    welcomeHeroTitle: '经营分析助手',
    welcomeDesc: '基于受控统计指标与全真业务数据，为您提供经营洞察、实时空闲场地、趋势分析与收益对比。',
    loadingText: '正在检索受控统计数据并生成分析报告...',
    promptCategories: [
      {
        category: '场地与场态',
        icon: Grid,
        color: '#059669',
        bg: '#ECFDF5',
        spotlightColor: 'rgba(5, 150, 105, 0.16)',
        items: [
          {
            title: '查当前空闲场地',
            desc: '实时查询当前有哪些场地空闲与在用占用情况',
            prompt: '帮我查一下当前哪些场地是空闲的'
          },
          {
            title: '场地利用率热力图',
            desc: '各时段与场地的高峰/空置利用率分布',
            prompt: '场地利用率热力图'
          },
          {
            title: '最近一周预约趋势',
            desc: '按日度分析客流走势、高峰时段分布',
            prompt: '最近一周预约趋势'
          }
        ]
      },
      {
        category: '经营大盘',
        icon: TrendCharts,
        color: '#2563EB',
        bg: '#EFF6FF',
        spotlightColor: 'rgba(37, 99, 235, 0.16)',
        items: [
          {
            title: '本月经营总览',
            desc: '查看当月总营收、订单量与会员客流统计',
            prompt: '本月经营总览'
          },
          {
            title: '各场馆经营对比',
            desc: '对比各馆坪效、场地利用率与营业额表现',
            prompt: '各场馆经营对比'
          }
        ]
      },
      {
        category: '财务与收益',
        icon: Money,
        color: '#D97706',
        bg: '#FFFBEB',
        spotlightColor: 'rgba(217, 119, 6, 0.16)',
        items: [
          {
            title: '本月财务收支趋势',
            desc: '统计收支明细、利润率与周期性变动',
            prompt: '本月财务收支趋势'
          },
          {
            title: '业务收入构成占比',
            desc: '场地租金、私教培训与商品销售占比分析',
            prompt: '业务收入构成占比'
          }
        ]
      }
    ],
    flatQuickPrompts: [
      '帮我查一下当前哪些场地是空闲的',
      '本月经营总览',
      '场地利用率热力图',
      '最近一周预约趋势',
      '各场馆经营对比',
      '本月财务收支趋势'
    ]
  },
  {
    type: 'BOOKING',
    label: '智能预订助手',
    icon: Calendar,
    tag: '智能预订',
    badgeText: '自然语言极速订场',
    badgeColor: '#ea580c',
    badgeIcon: Calendar,
    badgeGradient: 'linear-gradient(135deg, #ea580c 0%, #f97316 100%)',
    subtitle: '实时空闲查询 · 智能时段推荐 · 系统精准报价 · 确认后建单',
    welcomeHeroTitle: '智能预订助手',
    welcomeDesc: '用自然语言告诉我您想预约的场馆、日期与时段，我来为您查询空闲场地、智能核价并一键建单。',
    loadingText: '正在查询可用场地并试算系统报价...',
    promptCategories: [
      {
        category: '场地空闲速查',
        icon: Grid,
        color: '#059669',
        bg: '#ECFDF5',
        spotlightColor: 'rgba(5, 150, 105, 0.16)',
        items: [
          {
            title: '查当前空闲场地',
            desc: '实时查询当前有哪些空闲场地与对应单价',
            prompt: '帮我查一下当前哪些场地是空闲的'
          },
          {
            title: '这周末下午空场',
            desc: '查看本周六周日下午是否有空闲场地',
            prompt: '这周末下午有空闲场地吗'
          }
        ]
      },
      {
        category: '快捷预约建单',
        icon: Calendar,
        color: '#ea580c',
        bg: '#FFF7ED',
        spotlightColor: 'rgba(234, 88, 12, 0.16)',
        items: [
          {
            title: '明天晚间预约',
            desc: '预约1号馆明天19:00-21:00的场地',
            prompt: '帮我订1号馆明天19:00-21:00的场地'
          },
          {
            title: '后天指定场次',
            desc: '预约2号馆后天20点到22点3号场地',
            prompt: '2号馆后天20:00到22:00，3号场地'
          }
        ]
      },
      {
        category: '时段推荐与替代',
        icon: TrendCharts,
        color: '#2563EB',
        bg: '#EFF6FF',
        spotlightColor: 'rgba(37, 99, 235, 0.16)',
        items: [
          {
            title: '今晚黄金时段',
            desc: '看看今晚黄金时段还有没有空场',
            prompt: '看看今晚还有没有空场'
          },
          {
            title: '相邻时段智能推荐',
            desc: '满场时自动推荐相邻空闲替代时段',
            prompt: '明天晚上有场吗？没有的话推荐相邻时段'
          }
        ]
      }
    ],
    flatQuickPrompts: [
      '帮我查一下当前哪些场地是空闲的',
      '帮我订1号馆明天19:00-21:00的场地',
      '这周末下午有空闲场地吗',
      '看看今晚还有没有空场'
    ]
  },
  {
    type: 'SUPPORT',
    label: '场馆客服助手',
    icon: ChatDotRound,
    tag: '知识问答',
    badgeText: '7x24h 智能服务',
    badgeColor: '#0891b2',
    badgeIcon: ChatDotRound,
    badgeGradient: 'linear-gradient(135deg, #0891b2 0%, #06b6d4 100%)',
    subtitle: '官方规则库检索 · 动态价格回源 · 争议服务转人工',
    welcomeHeroTitle: '场馆客服助手',
    welcomeDesc: '为您解答场馆营业时间、收费标准、退改规则、器材租借等常见问题，实时回源官方数据。',
    loadingText: '正在检索官方规约知识库...',
    promptCategories: [
      {
        category: '营业与规约',
        icon: Grid,
        color: '#0891b2',
        bg: '#ECFEFF',
        spotlightColor: 'rgba(8, 145, 178, 0.16)',
        items: [
          {
            title: '营业时间咨询',
            desc: '查询场馆日常与节假日营业时段',
            prompt: '你们的营业时间是几点'
          },
          {
            title: '退订与退款规则',
            desc: '了解场地取消预约与退款政策',
            prompt: '场地预约后可以退订吗，规则是什么'
          }
        ]
      },
      {
        category: '价格与租借',
        icon: Money,
        color: '#D97706',
        bg: '#FFFBEB',
        spotlightColor: 'rgba(217, 119, 6, 0.16)',
        items: [
          {
            title: '实时收费标准',
            desc: '查询各场馆与各时段收费标准',
            prompt: '1号馆现在的收费标准是多少'
          },
          {
            title: '器材租借说明',
            desc: '羽毛球拍、球鞋租借价格与押金说明',
            prompt: '场馆提供球拍租借服务吗'
          }
        ]
      },
      {
        category: '人工支持',
        icon: ChatDotRound,
        color: '#6366f1',
        bg: '#EEF2FF',
        spotlightColor: 'rgba(99, 102, 241, 0.16)',
        items: [
          {
            title: '转接人工客服',
            desc: '退款争议或资金问题转人工处理',
            prompt: '我要转人工客服'
          }
        ]
      }
    ],
    flatQuickPrompts: [
      '你们的营业时间是几点',
      '场地预约后可以退订吗，规则是什么',
      '1号馆现在的收费标准是多少',
      '我要转人工客服'
    ]
  }
]

const activeAgentConfig = computed(() => {
  return agentTabs.find((t) => t.type === currentAgentType.value) || agentTabs[0]
})

const messages = ref([])
const loading = ref(false)
const conversationId = ref('')
const pendingActionId = ref('')

let seq = 0
function nextId(prefix) {
  seq += 1
  return `${prefix}-${Date.now()}-${seq}`
}

function getStorageKey(type = currentAgentType.value) {
  return `bmp_agent_session_${type}`
}

function saveLocalSession() {
  try {
    const session = {
      conversationId: conversationId.value,
      messages: messages.value
    }
    localStorage.setItem(getStorageKey(), JSON.stringify(session))
  } catch (e) {
    // 写入失败降级处理
  }
}

function restoreLocalSession() {
  try {
    const raw = localStorage.getItem(getStorageKey())
    if (raw) {
      const parsed = JSON.parse(raw)
      conversationId.value = parsed?.conversationId || ''
      messages.value = Array.isArray(parsed?.messages) ? parsed.messages : []
    } else {
      conversationId.value = ''
      messages.value = []
    }
  } catch (e) {
    conversationId.value = ''
    messages.value = []
  }
}

async function switchAgentTab(type) {
  if (currentAgentType.value === type || loading.value) return
  saveLocalSession()
  currentAgentType.value = type
  restoreLocalSession()
  nextTick(() => {
    if (messages.value.length === 0) {
      animateWelcome()
    }
  })
}

function animateWelcome() {
  const tl = gsap.timeline({ defaults: { ease: 'power3.out' } })
  tl.from('.welcome-hero__icon-circle', { scale: 0.5, opacity: 0, duration: 0.7, ease: 'back.out(1.8)' })
    .from('.welcome-hero__title', { y: 20, opacity: 0, duration: 0.5 }, '-=0.4')
    .from('.welcome-hero__desc', { y: 15, opacity: 0, duration: 0.4 }, '-=0.3')
    .from('.welcome-category-spotlight', { y: 35, opacity: 0, duration: 0.6, stagger: 0.1 }, '-=0.2')
    .from('.welcome-footer-features', { opacity: 0, y: 10, duration: 0.4 }, '-=0.2')
}

function animateBadgeFloating() {
  gsap.to('.agent-workspace__badge', {
    y: -3,
    duration: 2.2,
    repeat: -1,
    yoyo: true,
    ease: 'sine.inOut'
  })
}

onMounted(() => {
  restoreLocalSession()
  nextTick(() => {
    if (messages.value.length === 0) {
      animateWelcome()
    }
    animateBadgeFloating()
  })
})

async function handleNewSession() {
  try {
    await ElMessageBox.confirm(`确定要清空当前【${activeAgentConfig.value.label}】的会话并创建新会话吗？`, '新建会话', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning'
    })
    if (conversationId.value) {
      try {
        await deleteAgentConversation(conversationId.value)
      } catch (e) {
        // 删除失败静默降级
      }
    }
    conversationId.value = ''
    messages.value = []
    localStorage.removeItem(getStorageKey())
    ElMessage.success('已清空当前会话')
    nextTick(() => {
      animateWelcome()
    })
  } catch (e) {
    // 用户取消
  }
}

function goDashboard() {
  router.push('/dashboard')
}

function onQuickPrompt(text) {
  if (loading.value) return
  handleSend(text)
}

/** 惰性创建会话，返回 conversationId。 */
async function ensureConversation() {
  if (conversationId.value) return conversationId.value
  const res = await createAgentConversation(currentAgentType.value)
  conversationId.value = res?.data?.conversationId || ''
  saveLocalSession()
  return conversationId.value
}

/** 将错误转换为面向用户的友好提示文案。 */
function resolveErrorText(error) {
  const status = error?.response?.status
  if (status === 403) {
    return '❌ 您暂无访问经营分析的权限（仅限协会会长与场馆管理者）。'
  }
  if (status === 429) {
    return '⏳ 请求过于频繁，请稍候再试。'
  }
  if (status === 503 || status === 502 || status === 504 || status === 500) {
    return '⚠️ 智能分析引擎暂时不可用或正在维护，请稍后重试，或点击右上角「返回数据看板」查看数据。'
  }
  if (error?.isAxiosError || error?.request) {
    return '⚠️ 网络异常或智能服务未就绪，请稍后重试，或使用数据看板查看经营数据。'
  }
  return error?.message || '请求未能成功完成，请稍后重试。'
}

async function handleSend(text) {
  if (loading.value) return
  const content = String(text || '').trim()
  if (!content) return

  messages.value.push({
    id: nextId('user'),
    role: 'user',
    content
  })
  saveLocalSession()

  loading.value = true
  try {
    const cid = await ensureConversation()
    if (!cid) {
      throw new Error('会话创建失败，请稍后重试。')
    }
    const res = await sendAgentMessage(cid, {
      content,
      messageId: nextId('msg')
    })
    const data = res?.data || {}
    messages.value.push({
      id: nextId('agent'),
      role: 'agent',
      content: data.response || '（未返回内容）',
      type: data.type || 'text',
      requiresAction: Boolean(data.requiresAction),
      actions: Array.isArray(data.actions) ? data.actions : [],
      references: Array.isArray(data.references) ? data.references : [],
      traceId: data.traceId || ''
    })
  } catch (error) {
    messages.value.push({
      id: nextId('agent'),
      role: 'agent',
      content: resolveErrorText(error),
      error: true,
      rawContent: content,
      actions: [],
      references: []
    })
  } finally {
    loading.value = false
    saveLocalSession()
  }
}

async function handleConfirmAction({ message, action }) {
  const actId = action.actionId || action.action_id
  if (!actId || pendingActionId.value) return

  pendingActionId.value = actId
  try {
    const cid = await ensureConversation()
    const res = await confirmAgentAction(cid, actId)
    const data = res?.data || {}
    message.actionResolved = true
    messages.value.push({
      id: nextId('agent'),
      role: 'agent',
      content: data.response || '✅ 动作已确认并成功提交处理。',
      type: data.type || 'text',
      requiresAction: Boolean(data.requiresAction),
      actions: Array.isArray(data.actions) ? data.actions : [],
      references: Array.isArray(data.references) ? data.references : [],
      traceId: data.traceId || ''
    })
  } catch (error) {
    ElMessage.error(resolveErrorText(error))
  } finally {
    pendingActionId.value = ''
    saveLocalSession()
  }
}

async function handleRejectAction({ message, action }) {
  const actId = action.actionId || action.action_id
  if (!actId || pendingActionId.value) return

  pendingActionId.value = actId
  try {
    const cid = await ensureConversation()
    const res = await rejectAgentAction(cid, actId)
    const data = res?.data || {}
    message.actionResolved = true
    messages.value.push({
      id: nextId('agent'),
      role: 'agent',
      content: data.response || '🚫 动作已被取消。',
      type: data.type || 'text',
      requiresAction: Boolean(data.requiresAction),
      actions: Array.isArray(data.actions) ? data.actions : [],
      references: Array.isArray(data.references) ? data.references : [],
      traceId: data.traceId || ''
    })
  } catch (error) {
    ElMessage.error(resolveErrorText(error))
  } finally {
    pendingActionId.value = ''
    saveLocalSession()
  }
}

function handleRetry(msg) {
  if (loading.value) return
  const textToRetry = msg.rawContent
  if (textToRetry) {
    const idx = messages.value.findIndex((m) => m.id === msg.id)
    if (idx !== -1) {
      messages.value.splice(idx, 1)
    }
    const lastUserIdx = messages.value.findLastIndex((m) => m.role === 'user' && m.content === textToRetry)
    if (lastUserIdx !== -1) {
      messages.value.splice(lastUserIdx, 1)
    }
    handleSend(textToRetry)
  }
}
</script>

<style scoped>
.agent-workspace {
  display: flex;
  flex-direction: column;
  height: calc(100vh - 156px);
  min-height: 580px;
  background: #ffffff;
  border-radius: 16px;
  overflow: hidden;
  box-shadow: 0 4px 20px rgba(0, 0, 0, 0.05);
  border: 1px solid #e2e8f0;
}

/* 顶部导航 */
.agent-workspace__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 24px;
  border-bottom: 1px solid #e2e8f0;
  background: linear-gradient(180deg, #ffffff 0%, #fcfdfe 100%);
  flex-shrink: 0;
  z-index: 10;
}

.agent-workspace__title-wrap {
  display: flex;
  align-items: center;
  gap: 14px;
}

.agent-workspace__badge {
  width: 42px;
  height: 42px;
  border-radius: 12px;
  background: linear-gradient(135deg, #2563eb 0%, #7c3aed 100%);
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 20px;
  box-shadow: 0 4px 12px rgba(37, 99, 235, 0.25);
  flex-shrink: 0;
}

.agent-workspace__title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.agent-workspace__title {
  font-size: 16.5px;
  font-weight: 700;
  color: #0f172a;
  letter-spacing: 0.2px;
}

.agent-workspace__version-tag {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 99px;
  background: linear-gradient(135deg, #eff6ff 0%, #ede9fe 100%);
  border: 1px solid #c7d2fe;
  display: inline-flex;
  align-items: center;
}

.agent-workspace__subtitle {
  font-size: 12px;
  color: #64748b;
  margin-top: 3px;
  display: flex;
  align-items: center;
  gap: 6px;
}

.status-pulse-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #10b981;
  box-shadow: 0 0 0 2px rgba(16, 185, 129, 0.2);
  display: inline-block;
  animation: pulse-dot 2s infinite ease-in-out;
}

@keyframes pulse-dot {
  0%, 100% {
    transform: scale(0.9);
    box-shadow: 0 0 0 2px rgba(16, 185, 129, 0.2);
  }
  50% {
    transform: scale(1.1);
    box-shadow: 0 0 0 4px rgba(16, 185, 129, 0.35);
  }
}

/* 智能助手切换 Tabs */
.agent-workspace__tabs {
  display: flex;
  align-items: center;
  background: #f1f5f9;
  padding: 4px;
  border-radius: 12px;
  gap: 4px;
}

.workspace-tab {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  border-radius: 8px;
  font-size: 13px;
  font-weight: 500;
  color: #64748b;
  cursor: pointer;
  transition: all 0.25s cubic-bezier(0.4, 0, 0.2, 1);
  user-select: none;
}

.workspace-tab:hover {
  color: #1e293b;
  background: rgba(255, 255, 255, 0.6);
}

.workspace-tab.is-active {
  color: #2563eb;
  background: #ffffff;
  font-weight: 600;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.06);
}

.workspace-tab__icon {
  font-size: 15px;
}

.agent-workspace__actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.workspace-btn {
  border-radius: 99px;
  padding: 8px 16px;
  font-size: 13px;
  font-weight: 500;
  transition: all 0.2s ease;
}

.workspace-btn--ghost {
  border: 1px solid #e2e8f0;
  color: #64748b;
}

.workspace-btn--ghost:hover {
  border-color: #fca5a5;
  color: #ef4444;
  background: #fef2f2;
}

.workspace-btn--primary {
  background: linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%);
  border: none;
  box-shadow: 0 2px 8px rgba(37, 99, 235, 0.2);
}

.workspace-btn--primary:hover {
  transform: translateY(-1px);
  box-shadow: 0 4px 12px rgba(37, 99, 235, 0.3);
}

/* 主体容器 */
.agent-workspace__body {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: #f8fafc;
}

/* 首屏欢迎视图 */
.agent-workspace__welcome {
  flex: 1;
  overflow-y: auto;
  position: relative;
  display: flex;
  flex-direction: column;
}

.welcome-inner-container {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 32px 24px;
  min-height: 100%;
  box-sizing: border-box;
}

.welcome-hero {
  text-align: center;
  max-width: 680px;
  margin-bottom: 28px;
}

.welcome-hero__icon-circle {
  width: 64px;
  height: 64px;
  border-radius: 18px;
  background: linear-gradient(135deg, #3b82f6 0%, #8b5cf6 100%);
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 32px;
  margin: 0 auto 16px;
  box-shadow: 0 8px 24px rgba(59, 130, 246, 0.25);
  position: relative;
  cursor: pointer;
}

.welcome-hero__title {
  font-size: 22px;
  font-weight: 700;
  color: #0f172a;
  margin: 0 0 8px;
  letter-spacing: -0.3px;
}

.welcome-hero__desc {
  font-size: 13.5px;
  color: #64748b;
  margin: 0;
  line-height: 1.6;
}

/* 分类问题卡片网格 */
.welcome-cards-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 16px;
  max-width: 960px;
  width: 100%;
  margin-bottom: 28px;
}

.welcome-category-spotlight {
  height: 100%;
}

.welcome-category-card {
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: 100%;
  box-sizing: border-box;
}

.category-header {
  display: flex;
  align-items: center;
  gap: 8px;
}

.category-icon-wrap {
  width: 28px;
  height: 28px;
  border-radius: 8px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 15px;
}

.category-name {
  font-size: 13.5px;
  font-weight: 600;
  color: #1e293b;
}

.category-items {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.category-item-btn {
  background: #f8fafc;
  border: 1px solid #f1f5f9;
  border-radius: 10px;
  padding: 10px 12px;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
}

.category-item-btn:hover:not(.is-disabled) {
  background: #eff6ff;
  border-color: #bfdbfe;
  transform: translateY(-1.5px);
  box-shadow: 0 4px 12px rgba(37, 99, 235, 0.08);
}

.category-item-btn.is-disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.item-main {
  flex: 1;
  min-width: 0;
}

.item-title {
  font-size: 13px;
  font-weight: 600;
  color: #1e293b;
  margin-bottom: 2px;
}

.category-item-btn:hover:not(.is-disabled) .item-title {
  color: #2563eb;
}

.item-desc {
  font-size: 11.5px;
  color: #64748b;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.item-arrow {
  font-size: 13px;
  color: #94a3b8;
  transition: transform 0.2s ease, color 0.2s ease;
  flex-shrink: 0;
}

.category-item-btn:hover:not(.is-disabled) .item-arrow {
  color: #2563eb;
  transform: translateX(2px);
}

/* 底部特性标语 */
.welcome-footer-features {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  color: #64748b;
}

.feature-badge {
  display: flex;
  align-items: center;
  gap: 5px;
}

.feature-badge .el-icon {
  font-size: 13px;
  color: #3b82f6;
}

.feature-divider {
  color: #cbd5e1;
}

@media (max-width: 900px) {
  .welcome-cards-grid {
    grid-template-columns: 1fr;
  }
}
</style>
