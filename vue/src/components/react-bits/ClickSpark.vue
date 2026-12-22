<template>
  <div class="rb-click-spark-container" @click="handleClick">
    <canvas ref="canvasRef" class="rb-click-spark-canvas"></canvas>
    <slot />
  </div>
</template>

<script setup>
import { ref, onMounted, onBeforeUnmount } from 'vue'

const props = defineProps({
  sparkColor: {
    type: String,
    default: '#3b82f6'
  },
  sparkSize: {
    type: Number,
    default: 10
  },
  sparkRadius: {
    type: Number,
    default: 20
  },
  sparkCount: {
    type: Number,
    default: 8
  },
  duration: {
    type: Number,
    default: 400
  }
})

const canvasRef = ref(null)
let sparks = []
let animationId = null

function handleClick(e) {
  const canvas = canvasRef.value
  if (!canvas) return
  const rect = canvas.getBoundingClientRect()
  const x = e.clientX - rect.left
  const y = e.clientY - rect.top

  const now = performance.now()
  for (let i = 0; i < props.sparkCount; i++) {
    const angle = (2 * Math.PI * i) / props.sparkCount + (Math.random() - 0.5) * 0.4
    sparks.push({
      x,
      y,
      angle,
      startTime: now
    })
  }

  if (!animationId) {
    animationId = requestAnimationFrame(draw)
  }
}

function draw(timestamp) {
  const canvas = canvasRef.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  ctx.clearRect(0, 0, canvas.width, canvas.height)

  sparks = sparks.filter((spark) => {
    const elapsed = timestamp - spark.startTime
    if (elapsed >= props.duration) return false

    const progress = elapsed / props.duration
    const easeOut = 1 - Math.pow(1 - progress, 2)
    const distance = easeOut * props.sparkRadius
    const lineLen = (1 - progress) * props.sparkSize

    const x1 = spark.x + distance * Math.cos(spark.angle)
    const y1 = spark.y + distance * Math.sin(spark.angle)
    const x2 = spark.x + (distance + lineLen) * Math.cos(spark.angle)
    const y2 = spark.y + (distance + lineLen) * Math.sin(spark.angle)

    ctx.save()
    ctx.beginPath()
    ctx.moveTo(x1, y1)
    ctx.lineTo(x2, y2)
    ctx.strokeStyle = props.sparkColor
    ctx.lineWidth = 1.5 * (1 - progress)
    ctx.lineCap = 'round'
    ctx.globalAlpha = 1 - progress
    ctx.stroke()
    ctx.restore()

    return true
  })

  if (sparks.length > 0) {
    animationId = requestAnimationFrame(draw)
  } else {
    animationId = null
  }
}

function resizeCanvas() {
  const canvas = canvasRef.value
  if (!canvas) return
  const parent = canvas.parentElement
  if (!parent) return
  canvas.width = parent.clientWidth
  canvas.height = parent.clientHeight
}

let resizeObserver = null

onMounted(() => {
  resizeCanvas()
  if (canvasRef.value && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => {
      resizeCanvas()
    })
    resizeObserver.observe(canvasRef.value.parentElement)
  }
})

onBeforeUnmount(() => {
  if (animationId) {
    cancelAnimationFrame(animationId)
    animationId = null
  }
  if (resizeObserver) {
    resizeObserver.disconnect()
    resizeObserver = null
  }
})
</script>

<style scoped>
.rb-click-spark-container {
  position: relative;
  width: 100%;
  height: 100%;
}

.rb-click-spark-canvas {
  position: absolute;
  top: 0;
  left: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
  z-index: 100;
}
</style>
