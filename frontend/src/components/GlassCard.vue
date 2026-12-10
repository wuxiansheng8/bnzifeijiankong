<script setup lang="ts">
defineProps<{
  title?: string
  padding?: string
}>()

defineSlots<{
  default?: () => unknown
  extra?: () => unknown
}>()
</script>

<template>
  <section class="glass glass-hover glass-card" :style="{ padding: padding ?? '18px' }">
    <header v-if="title" class="glass-card__header">
      <div class="glass-card__title-wrap">
        <span class="glass-card__dot" aria-hidden="true">●</span>
        <h3 class="glass-card__title">{{ title }}</h3>
      </div>
      <div v-if="$slots.extra" class="glass-card__extra">
        <slot name="extra" />
      </div>
    </header>
    <div class="glass-card__body">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.glass-card {
  display: flex;
  flex-direction: column;
}

.glass-card__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}

.glass-card__title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.glass-card__dot {
  font-size: 10px;
  line-height: 1;
  color: var(--text-2);
  flex-shrink: 0;
}

.glass-card__title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  line-height: 1.3;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.glass-card__extra {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.glass-card__body {
  min-width: 0;
}
</style>
