<template>
  <div
    ref="cardRef"
    class="rb-spotlight-card"
    :class="[className, { 'is-hovered': isHovered }]"
    :style="cardStyle"
    @mouseenter="onMouseEnter"
    @mousemove="onMouseMove"
    @mouseleave="onMouseLeave"
  >
    <!-- 光斑聚光层 -->
    <div class="rb-spotlight-overlay"></div>
    <div class="rb-spotlight-content">
      <slot />
    </div>
  </div>
</template>

<script setup>
import { ref, computed } from 'vue'
import { gsap } from 'gsap'

const props = defineProps({
  spotlightColor: {
    type: String,
    default: 'rgba(59, 130, 246, 0.16)'
  },
  borderColor: {
    type: String,
    default: '#e2e8f0'
  },
  spotlightSize: {
    type: Number,
    default: 300
  },
  enableTilt: {
    type: Boolean,
    default: false
  },
  className: {
    type: String,
    default: ''
  }
})

const cardRef = ref(null)
const isHovered = ref(false)
const mouseX = ref(0)
const mouseY = ref(0)

const cardStyle = computed(() => ({
  '--mouse-x': `${mouseX.value}px`,
  '--mouse-y': `${mouseY.value}px`,
  '--spotlight-color': props.spotlightColor,
  '--spotlight-size': `${props.spotlightSize}px`,
  '--border-color': props.borderColor
}))

function onMouseEnter() {
  isHovered.value = true
}

function onMouseMove(e) {
  if (!cardRef.value) return
  const rect = cardRef.value.getBoundingClientRect()
  mouseX.value = e.clientX - rect.left
  mouseY.value = e.clientY - rect.top

  if (props.enableTilt) {
    const xMid = rect.width / 2
    const yMid = rect.height / 2
    const rotateX = ((mouseY.value - yMid) / yMid) * -5
    const rotateY = ((mouseX.value - xMid) / xMid) * 5

    gsap.to(cardRef.value, {
      rotateX,
      rotateY,
      duration: 0.3,
      ease: 'power1.out',
      transformPerspective: 1000
    })
  }
}

function onMouseLeave() {
  isHovered.value = false
  if (props.enableTilt && cardRef.value) {
    gsap.to(cardRef.value, {
      rotateX: 0,
      rotateY: 0,
      duration: 0.5,
      ease: 'power2.out'
    })
  }
}
</script>

<style scoped>
.rb-spotlight-card {
  position: relative;
  border-radius: 14px;
  border: 1px solid var(--border-color);
  background: #ffffff;
  overflow: hidden;
  transition: border-color 0.3s ease, box-shadow 0.3s ease;
}

.rb-spotlight-card:hover {
  border-color: rgba(59, 130, 246, 0.4);
  box-shadow: 0 8px 24px -4px rgba(37, 99, 235, 0.08);
}

.rb-spotlight-overlay {
  position: absolute;
  inset: 0;
  pointer-events: none;
  opacity: 0;
  transition: opacity 0.35s ease;
  background: radial-gradient(
    circle var(--spotlight-size) at var(--mouse-x) var(--mouse-y),
    var(--spotlight-color),
    transparent 75%
  );
  z-index: 1;
}

.rb-spotlight-card.is-hovered .rb-spotlight-overlay {
  opacity: 1;
}

.rb-spotlight-content {
  position: relative;
  z-index: 2;
  height: 100%;
}
</style>
