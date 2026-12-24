<script setup>
import GuardIcon from "./GuardIcon.vue";
import Poster from "./Poster.vue";
defineProps({ items: Array, label: String, hint: String });
const selection = defineModel();
</script>
<template>
  <VAutocomplete
    v-model="selection"
    class="subscription-picker"
    :label="label"
    :items="items"
    :hint="hint"
    persistent-hint
    chips
    closable-chips
    multiple
    clearable
    variant="outlined"
    density="comfortable"
  >
    <template #item="{ props, item }">
      <VListItem v-bind="props">
        <template #prepend="{ isSelected }">
          <VCheckboxBtn
            :model-value="isSelected"
            :ripple="false"
            tabindex="-1"
            style="pointer-events: none"
          />
          <Poster
            :row="item.raw || item"
            class="me-3 my-1"
            style="width: 34px"
          />
        </template>
      </VListItem>
    </template>
    <template #chip="{ props, item }">
      <VChip v-bind="props" closable class="selection">
        <Poster
          :row="item.raw || item"
          style="width: 18px; border-radius: 3px"
          class="me-2"
        />
        <span class="text-truncate">{{ item.title }}</span>
        <template #close><GuardIcon name="close" :size="15" /></template>
      </VChip>
    </template>
  </VAutocomplete>
</template>
<style scoped>
.subscription-picker :deep(.v-field__input > input) {
  min-width: 48px;
}
.selection {
  max-width: 100%;
  padding-inline-start: 5px;
}
.selection :deep(.v-chip__content) {
  min-width: 0;
}
</style>
