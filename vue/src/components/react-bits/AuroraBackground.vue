<template>
  <div class="rb-aurora-wrapper">
    <div class="rb-aurora-container">
      <div class="rb-aurora-blob blob-1"></div>
      <div class="rb-aurora-blob blob-2"></div>
      <div class="rb-aurora-blob blob-3"></div>
      <div class="rb-aurora-grid-overlay"></div>
    </div>
    <div class="rb-aurora-content">
      <slot />
    </div>
  </div>
</template>

<script setup>
defineProps({
  showGrid: {
    type: Boolean,
    default: true
  }
})
</script>

<style scoped>
.rb-aurora-wrapper {
  position: relative;
  width: 100%;
  height: 100%;
  overflow: hidden;
}

.rb-aurora-container {
  position: absolute;
  inset: 0;
  pointer-events: none;
  overflow: hidden;
  z-index: 0;
}

.rb-aurora-blob {
  position: absolute;
  filter: blur(70px);
  opacity: 0.45;
  border-radius: 50%;
  mix-blend-mode: multiply;
  animation: aurora-drift 14s infinite alternate ease-in-out;
}

.blob-1 {
  width: 480px;
  height: 380px;
  background: radial-gradient(circle, rgba(59, 130, 246, 0.6) 0%, rgba(37, 99, 235, 0) 70%);
  top: -60px;
  left: 15%;
  animation-duration: 12s;
}

.blob-2 {
  width: 420px;
  height: 340px;
  background: radial-gradient(circle, rgba(139, 92, 246, 0.5) 0%, rgba(124, 58, 237, 0) 70%);
  top: 10%;
  right: 15%;
  animation-duration: 16s;
  animation-delay: -4s;
}

.blob-3 {
  width: 400px;
  height: 300px;
  background: radial-gradient(circle, rgba(6, 182, 212, 0.45) 0%, rgba(14, 165, 233, 0) 70%);
  bottom: 5%;
  left: 35%;
  animation-duration: 18s;
  animation-delay: -8s;
}

.rb-aurora-grid-overlay {
  position: absolute;
  inset: 0;
  background-image: radial-gradient(rgba(148, 163, 184, 0.15) 1px, transparent 1px);
  background-size: 24px 24px;
  mask-image: radial-gradient(ellipse 70% 60% at 50% 40%, #000 60%, transparent 100%);
  -webkit-mask-image: radial-gradient(ellipse 70% 60% at 50% 40%, #000 60%, transparent 100%);
  opacity: 0.8;
}

@keyframes aurora-drift {
  0% {
    transform: translate(0, 0) scale(1) rotate(0deg);
  }
  50% {
    transform: translate(40px, 30px) scale(1.12) rotate(15deg);
  }
  100% {
    transform: translate(-30px, 50px) scale(0.92) rotate(-10deg);
  }
}

.rb-aurora-content {
  position: relative;
  z-index: 1;
  width: 100%;
  height: 100%;
}
</style>
