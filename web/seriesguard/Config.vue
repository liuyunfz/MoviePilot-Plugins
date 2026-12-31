<script setup>
import { onMounted, ref } from "vue";
import GuardHeader from "./GuardHeader.vue";
import GuardIcon from "./GuardIcon.vue";
import SubscriptionPicker from "./SubscriptionPicker.vue";
const props = defineProps(["api", "initialConfig"]);
const emit = defineEmits(["close", "switch", "save"]);
const form = ref({
  enabled: false,
  auto: true,
  ahead: true,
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
    <GuardHeader
      class="mb-3"
      config
      @switch="emit('switch')"
      @close="emit('close')"
    />
    <VAlert v-if="error" type="warning">{{ error }}</VAlert>
    <VProgressLinear v-else-if="!options" indeterminate />
    <template v-else>
      <VSwitch
        class="enable mb-4"
        v-model="form.enabled"
        color="primary"
        inset
        label="启用连载订阅保护"
        hide-details
      />
      <section class="settings">
        <h4><GuardIcon name="shield" />追平后暂缓完成</h4>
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
          variant="outlined"
          persistent-hint
          density="comfortable"
          v-model="form.days"
          label="观察期"
          :items="options.periods.map((n) => ({ title: n + ' 天', value: n }))"
          :disabled="!form.auto"
          hint="每次追平新集数后重新计时，确认完结时提前放行。"
          class="mb-4"
        />
        <VSwitch
          v-model="form.ahead"
          :disabled="!options.supports_ahead"
          color="primary"
          label="追平后预留下一批搜索集数"
          hide-details
        />
        <p v-if="options.supports_ahead" class="text-body-2 mb-4">
          根据近期追平记录预留 1–4 集，记录不足时先搜 1 集。MP
          会显示临时总集数，按原规则搜索和下载。手动总集数不变。
        </p>
        <p v-else class="text-body-2 mb-4">当前 MP 版本不支持调整搜索集数。</p>
        <SubscriptionPicker
          v-model="form.pinned"
          label="长期保留"
          :items="options.items"
          hint="即使标注完结也保留，适合长期停播或不定期更新的剧集。"
          class="mb-4"
        />
        <SubscriptionPicker
          v-model="form.excluded"
          label="排除订阅"
          :items="options.items"
          hint="优先于长期保留，交由 MoviePilot 判断完成。"
        />
      </section>
      <section class="settings">
        <h4><GuardIcon name="scan" />扫描订阅历史</h4>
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
          variant="outlined"
          persistent-hint
          density="comfortable"
          v-model="form.scope"
          label="按订阅完成时间筛选"
          :items="
            options.scopes.map((n) => ({
              title: n ? '近 ' + n + ' 天' : '全部历史',
              value: n,
            }))
          "
          hint="手动扫描也使用此范围。历史较多时，缩小范围可减少数据源请求。"
        />
      </section>
      <div class="d-flex justify-end">
        <VBtn
          color="primary"
          variant="flat"
          rounded="lg"
          @click="emit('save', { ...form })"
          >保存设置</VBtn
        >
      </div>
    </template>
  </div>
</template>
<style scoped>
.enable {
  border-radius: 12px;
  background: rgba(var(--v-theme-primary), 0.07);
  padding: 0 16px;
}
.settings {
  border: 1px solid rgba(var(--v-theme-on-surface), 0.14);
  border-radius: 14px;
  padding: 17px;
  margin-bottom: 16px;
}
.settings h4 {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 16px;
}
.settings h4 svg {
  color: rgb(var(--v-theme-primary));
}
.settings p {
  color: rgba(var(--v-theme-on-surface), 0.72);
}
</style>
