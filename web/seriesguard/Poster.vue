<script setup>
import { computed, ref, watch } from "vue";
import GuardIcon from "./GuardIcon.vue";
const props = defineProps({ row: { type: Object, required: true } });
const urls = computed(() => [
  ...new Set(
    [props.row.poster, props.row.backdrop].filter(
      (url) => typeof url === "string" && /^(https?:\/\/|\/)/i.test(url),
    ),
  ),
]);
const index = ref(0);
watch(urls, () => {
  index.value = 0;
});
</script>
<template>
  <span class="poster" aria-hidden="true">
    <img
      v-if="urls[index]"
      :key="urls[index]"
      :src="urls[index]"
      alt=""
      loading="lazy"
      decoding="async"
      referrerpolicy="no-referrer"
      @error="index++"
    />
    <GuardIcon v-else name="tv" :size="28" style="max-width: 60%" />
    <slot />
  </span>
</template>
<style scoped>
.poster {
  position: relative;
  display: inline-grid;
  place-items: center;
  flex: none;
  overflow: hidden;
  aspect-ratio: 2/3;
  border-radius: 7px;
  color: rgb(var(--v-theme-primary));
  background:
    linear-gradient(
      145deg,
      rgba(var(--v-theme-primary), 0.16),
      rgba(var(--v-theme-primary), 0.04)
    ),
    rgb(var(--v-theme-surface));
}
img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
}
</style>
