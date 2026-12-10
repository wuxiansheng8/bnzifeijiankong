<script setup lang="ts">
import { ref, watch, onMounted, onUnmounted } from 'vue'

const props = defineProps<{
  to: number
}>()

const display = ref<string>('00:00:00')
let timer: ReturnType<typeof setInterval> | null = null

function stopTimer(): void {
  if (timer !== null) {
    clearInterval(timer)
    timer = null
  }
}

function formatRemaining(targetMs: number): { text: string; done: boolean } {
  const diffSec = Math.max(0, Math.floor((targetMs - Date.now()) / 1000))
  if (diffSec <= 0) {
    return { text: '00:00:00', done: true }
  }
  const h = Math.floor(diffSec / 3600)
  const m = Math.floor((diffSec % 3600) / 60)
  const s = diffSec % 60
  const pad = (n: number): string => String(n).padStart(2, '0')
  return { text: `${pad(h)}:${pad(m)}:${pad(s)}`, done: false }
}

function tick(): void {
  const { text, done } = formatRemaining(props.to)
  display.value = text
  if (done) {
    stopTimer()
  }
}

function startTimer(): void {
  stopTimer()
  tick()
  if (props.to > Date.now()) {
    timer = setInterval(tick, 1000)
  }
}

watch(
  () => props.to,
  () => {
    startTimer()
  }
)

onMounted(() => {
  startTimer()
})

onUnmounted(() => {
  stopTimer()
})
</script>

<template>
  <span class="tabular-nums">{{ display }}</span>
</template>

<style scoped>
.tabular-nums {
  font-variant-numeric: tabular-nums;
}
</style>
