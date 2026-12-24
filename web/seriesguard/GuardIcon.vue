<script setup>
defineProps({ name: String, size: { type: Number, default: 18 } });
const paths = {
  shield:
    "M12 2 3.5 5.5v5c0 5.2 3.2 9 8.5 11.5 5.3-2.5 8.5-6.3 8.5-11.5v-5L12 2Z M10 8.5l5 3-5 3Z",
  refresh: "M20.5 10a8.5 8.5 0 1 0-1 6 M20.5 4v6h-6",
  close: "M6 6l12 12M18 6 6 18",
  controls:
    "M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM17 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
  tv: "M4 5h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM8 22h8M10 9l5 3-5 3Z",
  scan: "M3 8V5a2 2 0 0 1 2-2h3m8 0h3a2 2 0 0 1 2 2v3m0 8v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3M2 12h20",
  history: "M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l3 2",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 7v5l3 2",
  check: "m5 12 4 4L19 6",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  list: "M11 6h10M11 12h10m-10 6h10M3 6l1 1 3-3M3 12l1 1 3-3M3 18l1 1 3-3",
  plus: "M12 5v14M5 12h14",
};
</script>
<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.85"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    style="flex-shrink: 0; vertical-align: middle"
  >
    <path :d="paths[name]" />
  </svg>
</template>
