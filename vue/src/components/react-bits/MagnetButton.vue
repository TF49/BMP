<template>
  <div
    ref="magnetRef"
    class="rb-magnet-wrapper"
    @mousemove="onMouseMove"
    @mouseleave="onMouseLeave"
  >
    <slot />
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { gsap } from 'gsap'

const props = defineProps({
  strength: {
    type: Number,
    default: 0.35
  },
  duration: {
    type: Number,
    default: 0.4
  }
})

const magnetRef = ref(null)

function onMouseMove(e) {
  const el = magnetRef.value
  if (!el) return
  const rect = el.getBoundingClientRect()
  const x = (e.clientX - (rect.left + rect.width / 2)) * props.strength
  const y = (e.clientY - (rect.top + rect.height / 2)) * props.strength

  gsap.to(el, {
    x,
    y,
    duration: props.duration,
    ease: 'power2.out'
  })
}

function onMouseLeave() {
  const el = magnetRef.value
  if (!el) return
  gsap.to(el, {
    x: 0,
    y: 0,
    duration: 0.6,
    ease: 'elastic.out(1, 0.4)'
  })
}
</script>

<style scoped>
.rb-magnet-wrapper {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  will-change: transform;
}
</style>
