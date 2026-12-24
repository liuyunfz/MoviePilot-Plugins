<script setup>
import GuardIcon from "./GuardIcon.vue";
defineProps({ config: Boolean, busy: Boolean });
const emit = defineEmits(["switch", "close", "refresh"]);
</script>
<template>
  <header class="guard-header">
    <span class="mark"><GuardIcon name="shield" :size="24" /></span>
    <h3>连载订阅保护</h3>
    <button
      v-if="!config"
      aria-label="刷新"
      title="刷新"
      :disabled="busy"
      @click="emit('refresh')"
    >
      <GuardIcon name="refresh" />
    </button>
    <button @click="emit('switch')" :aria-label="config ? '历史恢复' : '设置'">
      <GuardIcon :name="config ? 'history' : 'controls'" />{{
        config ? "历史恢复" : "设置"
      }}
    </button>
    <button aria-label="关闭" title="关闭" @click="emit('close')">
      <GuardIcon name="close" :size="20" />
    </button>
  </header>
</template>
<style scoped>
.guard-header,
button,
.mark {
  display: flex;
  align-items: center;
}
.guard-header {
  gap: 6px;
  flex-wrap: wrap;
}
.mark {
  justify-content: center;
  width: 36px;
  height: 36px;
  background: rgb(var(--v-theme-primary));
  color: rgb(var(--v-theme-on-primary));
  border-radius: 11px;
}
h3 {
  font-size: 18px;
  letter-spacing: 0.01em;
  margin: 0 auto 0 4px;
}
button {
  font: inherit;
  font-size: 14px;
  gap: 6px;
  height: 36px;
  justify-content: center;
  padding: 0 8px;
  color: inherit;
  cursor: pointer;
  border-radius: 9px;
}
button:hover {
  background: rgba(var(--v-theme-on-surface), 0.06);
}
button:disabled {
  opacity: 0.5;
}
@media (max-width: 430px) {
  h3 {
    font-size: 16px;
  }
  .guard-header {
    gap: 2px;
  }
  button {
    padding: 0 6px;
  }
}
</style>
