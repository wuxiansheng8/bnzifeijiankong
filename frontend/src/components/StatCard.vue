<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  label: string
  value: string | number
  unit?: string
  trend?: 'up' | 'down' | 'flat'
  color?: string
}>()

const valueColor = computed<string>(() => {
  if (props.trend === 'up') return '#16a34a'
  if (props.trend === 'down') return '#ef4444'
  return props.color ?? 'var(--text-1)'
})
</script>

<template>
  <div class="glass glass-hover stat-card">
    <div class="stat-card__label">{{ label }}</div>
    <div class="stat-card__value-row">
      <span class="stat-card__value tabular-nums" :style="{ color: valueColor }">{{ value }}</span>
      <span v-if="unit" class="stat-card__unit">{{ unit }}</span>
    </div>
  </div>
</template>

<style scoped>
.stat-card {
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.stat-card__label {
  font-size: 12px;
  line-height: 1.3;
  color: var(--text-2);
}

.stat-card__value-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
}

.stat-card__value {
  font-size: 26px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  line-height: 1.15;
}

.stat-card__unit {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-2);
}
</style>
