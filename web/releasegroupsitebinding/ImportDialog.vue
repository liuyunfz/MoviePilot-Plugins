<script setup>
import { ref, computed, onMounted } from "vue";
const props = defineProps({ api: Object, sites: Array, revision: Number });
const emit = defineEmits(["close", "imported"]);
const state = ref(null),
  error = ref(""),
  busy = ref(false),
  query = ref("");
const selected = ref([]),
  choices = ref({});
const rows = computed(() =>
  (state.value?.rows || []).filter((r) =>
    [r.name, ...r.members]
      .join(" ")
      .toLowerCase()
      .includes((query.value || "").trim().toLowerCase()),
  ),
);
const names = (ids) =>
  ids
    .map((id) => props.sites.find((s) => s.id === id)?.name || "#" + id)
    .join("、");
async function refresh() {
  busy.value = true;
  error.value = "";
  selected.value = [];
  choices.value = {};
  try {
    state.value = await props.api.get("plugin/ReleaseGroupSiteBinding/catalog");
  } catch (e) {
    error.value = e.response?.data?.detail || "读取规则库失败，请重试";
  } finally {
    busy.value = false;
  }
}
function toggle(id) {
  selected.value = selected.value.includes(id)
    ? selected.value.filter((x) => x !== id)
    : [...selected.value, id];
}
async function submit() {
  busy.value = true;
  error.value = "";
  try {
    const result = await props.api.post(
      "plugin/ReleaseGroupSiteBinding/action",
      {
        op: "import",
        revision: props.revision,
        stamp: state.value.stamp,
        ids: selected.value,
        choices: choices.value,
      },
    );
    emit("imported", result.changes);
  } catch (e) {
    error.value = e.response?.data?.detail || "导入失败，请检查所选分类并重试";
  } finally {
    busy.value = false;
  }
}
onMounted(refresh);
</script>
<template>
  <VDialog
    :model-value="true"
    :fullscreen="$vuetify.display.smAndDown"
    max-width="700"
    :persistent="busy"
    @update:model-value="(v) => !v && emit('close')"
  >
    <VCard>
      <VCardTitle class="d-flex align-center justify-space-between"
        >同步仓库站点规则
        <VBtn
          icon="mdi-close"
          variant="text"
          aria-label="关闭"
          :disabled="busy"
          @click="emit('close')"
        />
      </VCardTitle>
      <VCardText style="max-height: 68vh; overflow: auto">
        <VAlert v-if="error" type="error" class="mb-3">{{ error }}</VAlert>
        <div class="d-flex align-center mb-3">
          <span v-if="state">{{ state.origin }} · {{ state.version }}</span>
          <VSpacer /><VBtn
            size="small"
            variant="text"
            :disabled="busy"
            @click="refresh"
            >重新获取</VBtn
          >
        </div>
        <VTextField
          v-model="query"
          label="搜索官组或成员"
          prepend-inner-icon="mdi-magnify"
          clearable
          @click:clear="query = ''"
        />
        <VProgressLinear v-if="busy" indeterminate />
        <VList v-if="state">
          <VListItem v-for="r in rows" :key="r.id" class="border-b py-2">
            <template #prepend
              ><VCheckboxBtn
                :model-value="selected.includes(r.id)"
                :aria-label="r.name"
                :disabled="busy || r.status === '已导入'"
                @update:model-value="toggle(r.id)"
            /></template>
            <VListItemTitle
              >{{ r.name }}
              <VChip size="x-small">{{ r.status }}</VChip></VListItemTitle
            >
            <div class="text-body-2">{{ r.members.join(" · ") }}</div>
            <details v-if="r.status === '可更新'">
              <summary>查看变更</summary>
              <div>
                加入 {{ r.added.join("、") || "无" }} · 移除
                {{ r.removed.join("、") || "无" }}
              </div>
            </details>
            <small v-if="r.sites.length"
              >将影响已启用绑定：{{ names(r.sites) }}</small
            >
            <VSelect
              v-if="r.conflicts.length && selected.includes(r.id)"
              v-model="choices[r.id]"
              :label="'成员冲突：' + r.conflicts.join('、')"
              :items="[
                { title: '保留本地', value: 'local' },
                { title: '采用仓库值', value: 'repo' },
              ]"
            />
          </VListItem>
          <VListItem v-if="!rows.length">没有匹配的官组</VListItem>
        </VList>
      </VCardText>
      <VCardActions
        ><VSpacer /><VBtn :disabled="busy" @click="emit('close')">取消</VBtn>
        <VBtn
          color="primary"
          variant="flat"
          :disabled="busy || !selected.length"
          @click="submit"
          >确认导入（{{ selected.length }}）</VBtn
        >
      </VCardActions>
    </VCard>
  </VDialog>
</template>
