<script setup>
import { onMounted, ref } from "vue";
const props = defineProps(["api", "initialConfig"]);
const emit = defineEmits(["close", "switch", "save"]);
const form = ref({
  enabled: false,
  auto: true,
  days: 21,
  pinned: [],
  excluded: [],
  daily: true,
  scope: 0,
  ...JSON.parse(JSON.stringify(props.initialConfig || {})),
});
const options = ref(null);
const error = ref("");
onMounted(async () => {
  try {
    options.value = await props.api.get("plugin/SeriesGuard/options");
    error.value = options.value.warning;
  } catch {
    error.value = "无法读取订阅，请关闭后重新打开设置。";
  }
});
</script>

<template>
  <div class="pa-4">
    <header class="d-flex align-center ga-2 mb-3">
      <h3>连载订阅保护</h3>
      <VSpacer />
      <VBtn size="small" variant="text" @click="emit('switch')">历史恢复</VBtn>
      <VBtn
        icon
        size="small"
        variant="text"
        aria-label="关闭"
        @click="emit('close')"
        ><span style="font-size: 22px">×</span></VBtn
      >
    </header>
    <VAlert v-if="error" type="warning">{{ error }}</VAlert>
    <VProgressLinear v-else-if="!options" indeterminate />
    <template v-else>
      <VSwitch
        v-model="form.enabled"
        color="primary"
        label="启用插件"
        hide-details
      />
      <VCard variant="outlined" class="pa-4 mb-4">
        <h4>追平后暂缓完成</h4>
        <VSwitch
          v-model="form.auto"
          color="primary"
          label="自动保护普通剧集订阅"
          hide-details
        />
        <p class="text-body-2 mb-4">
          关闭后仅保护长期保留名单中的剧集。特别篇、洗版和手动总集数订阅除外。
        </p>
        <VSelect
          v-model="form.days"
          label="观察期"
          :items="options.periods.map((n) => ({ title: n + ' 天', value: n }))"
          :disabled="!form.auto"
          hint="每次追平新集数后重新计时，确认完结时提前放行。"
          persistent-hint
          class="mb-4"
        />
        <VAutocomplete
          v-model="form.pinned"
          label="长期保留"
          :items="options.items"
          chips
          closable-chips
          multiple
          clearable
          hint="即使标注完结也保留，适合长期停播或不定期更新的剧集。"
          persistent-hint
          class="mb-4"
        />
        <VAutocomplete
          v-model="form.excluded"
          label="排除订阅"
          :items="options.items"
          chips
          closable-chips
          multiple
          clearable
          hint="优先于长期保留，交由 MoviePilot 判断完成。"
          persistent-hint
        />
      </VCard>
      <VCard variant="outlined" class="pa-4 mb-4">
        <h4>扫描订阅历史</h4>
        <VSwitch
          v-model="form.daily"
          color="primary"
          label="每天 04:10 自动扫描"
          hide-details
        />
        <p class="text-body-2 mb-4">
          首次启用后约 30
          秒开始扫描。本季集数增加、已有后续集预告，或近期反复追平且仍标为连载时会列为候选。需在「历史恢复」中勾选并确认。
        </p>
        <VSelect
          v-model="form.scope"
          label="按订阅完成时间筛选"
          :items="
            options.scopes.map((n) => ({
              title: n ? '近 ' + n + ' 天' : '全部历史',
              value: n,
            }))
          "
          hint="手动扫描也使用此范围。历史较多时，缩小范围可减少数据源请求。"
          persistent-hint
        />
      </VCard>
      <div class="d-flex justify-end">
        <VBtn color="primary" @click="emit('save', { ...form })">保存设置</VBtn>
      </div>
    </template>
  </div>
</template>
