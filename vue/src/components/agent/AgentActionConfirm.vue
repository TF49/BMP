<template>
  <div class="agent-action-confirm" :class="{ 'is-resolved': disabled }">
    <div class="agent-action-confirm__header">
      <div class="agent-action-confirm__icon">
        <el-icon><Lock /></el-icon>
      </div>
      <div class="agent-action-confirm__head-text">
        <div class="agent-action-confirm__title">{{ title }}</div>
        <div class="agent-action-confirm__tag">受控操作确认</div>
      </div>
    </div>
    
    <div v-if="description" class="agent-action-confirm__desc">
      {{ description }}
    </div>

    <div class="agent-action-confirm__actions">
      <el-button
        type="primary"
        class="confirm-btn"
        :loading="loading"
        :disabled="disabled"
        @click="onConfirm"
      >
        <el-icon><Check /></el-icon>
        <span>{{ confirmText }}</span>
      </el-button>
      <el-button
        class="reject-btn"
        :disabled="loading || disabled"
        @click="onReject"
      >
        <el-icon><Close /></el-icon>
        <span>{{ rejectText }}</span>
      </el-button>
      <span v-if="disabled" class="agent-action-confirm__status-text">
        该操作已被处理
      </span>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { Lock, Check, Close } from '@element-plus/icons-vue'

const props = defineProps({
  // 单个待执行动作：{ actionId, title, description, confirmText, rejectText, ... }
  action: {
    type: Object,
    required: true
  },
  // 该动作是否处理中（提交确认/拒绝时禁用）
  loading: {
    type: Boolean,
    default: false
  },
  // 是否已被处理（一次性消费后禁用）
  disabled: {
    type: Boolean,
    default: false
  }
})

const emit = defineEmits(['confirm', 'reject'])

const title = computed(() => props.action?.title || '请确认以下操作')
const description = computed(() => props.action?.description || '')
const confirmText = computed(() => props.action?.confirmText || '确认执行')
const rejectText = computed(() => props.action?.rejectText || '取消')

function onConfirm() {
  emit('confirm', props.action)
}

function onReject() {
  emit('reject', props.action)
}
</script>

<style scoped>
.agent-action-confirm {
  margin-top: 14px;
  padding: 16px 18px;
  border-radius: 12px;
  border: 1px solid #fed7aa;
  background: linear-gradient(180deg, #fffbeb 0%, #fff 100%);
  box-shadow: 0 4px 14px rgba(245, 158, 11, 0.08);
  transition: all 0.25s ease;
}

.agent-action-confirm.is-resolved {
  opacity: 0.75;
  border-color: #e2e8f0;
  background: #f8fafc;
  box-shadow: none;
}

.agent-action-confirm__header {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 8px;
}

.agent-action-confirm__icon {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  background: #fef3c7;
  color: #d97706;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 16px;
  flex-shrink: 0;
}

.agent-action-confirm__head-text {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.agent-action-confirm__title {
  font-size: 14px;
  font-weight: 600;
  color: #92400e;
}

.agent-action-confirm__tag {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 99px;
  background: #fde68a;
  color: #b45309;
  font-weight: 500;
}

.agent-action-confirm__desc {
  color: #4b5563;
  font-size: 13px;
  line-height: 1.6;
  margin: 6px 0 14px;
  white-space: pre-wrap;
  background: rgba(255, 255, 255, 0.7);
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid rgba(254, 215, 170, 0.5);
}

.agent-action-confirm__actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.confirm-btn {
  background: linear-gradient(135deg, #2563eb, #1d4ed8);
  border: none;
  font-weight: 500;
  border-radius: 8px;
}

.reject-btn {
  border-radius: 8px;
}

.agent-action-confirm__status-text {
  font-size: 12px;
  color: #94a3b8;
  margin-left: 6px;
}
</style>
