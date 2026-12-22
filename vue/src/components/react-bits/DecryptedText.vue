<template>
  <span
    class="rb-decrypted-text"
    :class="className"
    @mouseenter="onHover"
  >
    {{ displayText }}
  </span>
</template>

<script setup>
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'

const props = defineProps({
  text: {
    type: String,
    required: true
  },
  speed: {
    type: Number,
    default: 40
  },
  maxIterations: {
    type: Number,
    default: 12
  },
  sequential: {
    type: Boolean,
    default: true
  },
  animateOnMount: {
    type: Boolean,
    default: true
  },
  characters: {
    type: String,
    default: 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!@#$%&*?_~'
  },
  className: {
    type: String,
    default: ''
  }
})

const displayText = ref(props.text)
let intervalId = null
let isAnimating = false

function getRandomChar() {
  const chars = props.characters
  return chars[Math.floor(Math.random() * chars.length)]
}

function startDecryption() {
  if (isAnimating) return
  isAnimating = true
  const target = props.text
  const len = target.length
  let iteration = 0

  if (intervalId) clearInterval(intervalId)

  intervalId = setInterval(() => {
    let result = ''
    let completed = 0

    for (let i = 0; i < len; i++) {
      if (target[i] === ' ') {
        result += ' '
        completed++
        continue
      }

      if (props.sequential) {
        // 逐字揭秘
        const charProgress = Math.floor(iteration / 2)
        if (i < charProgress) {
          result += target[i]
          completed++
        } else {
          result += getRandomChar()
        }
      } else {
        if (iteration >= props.maxIterations) {
          result += target[i]
          completed++
        } else {
          result += getRandomChar()
        }
      }
    }

    displayText.value = result
    iteration++

    if (completed >= len || iteration > props.maxIterations * 2 + len * 2) {
      clearInterval(intervalId)
      intervalId = null
      displayText.value = target
      isAnimating = false
    }
  }, props.speed)
}

function onHover() {
  if (!isAnimating) {
    startDecryption()
  }
}

watch(
  () => props.text,
  () => {
    startDecryption()
  }
)

onMounted(() => {
  if (props.animateOnMount) {
    startDecryption()
  }
})

onBeforeUnmount(() => {
  if (intervalId) {
    clearInterval(intervalId)
    intervalId = null
  }
})
</script>

<style scoped>
.rb-decrypted-text {
  display: inline-block;
  font-family: inherit;
  letter-spacing: inherit;
}
</style>
