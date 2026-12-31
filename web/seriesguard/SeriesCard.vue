<script setup>
import { computed, ref, watch } from "vue";
import GuardIcon from "./GuardIcon.vue";
import Poster from "./Poster.vue";
const props = defineProps({
  row: { type: Object, required: true },
  mode: String,
  disabled: Boolean,
  selected: Boolean,
  single: Boolean,
});
const emit = defineEmits(["toggle"]);
const candidate = computed(() => props.mode === "scan");
const wideArt = ref(false);
watch(
  () => props.row.backdrop,
  () => {
    wideArt.value = false;
  },
);
const badge = computed(() => {
  const r = props.row;
  if (props.mode === "watch")
    return [r.pinned ? "长期保留" : "观察中", "primary", "shield"];
  if (props.mode === "report")
    return [
      r.status,
      { 已恢复: "success", 失败: "error", 跳过: "warning" }[r.status],
      { 已恢复: "check", 失败: "close", 跳过: "arrow" }[r.status],
    ];
  return r.waiting
    ? ["等待更新", "warning", "clock"]
    : ["新增 " + (r.current - r.old) + " 集", "success", "plus"];
});
const date = computed(() =>
  props.mode === "watch"
    ? new Date(props.row.since * 1000).toLocaleDateString("zh-CN")
    : props.row.date?.slice(0, 10),
);
</script>
<template>
  <component
    :is="candidate ? 'label' : 'article'"
    class="series"
    :class="{ selectable: candidate, selected, disabled, single }"
  >
    <img
      v-if="single && row.backdrop && !wideArt"
      class="scene"
      :src="row.backdrop"
      alt=""
      loading="lazy"
      referrerpolicy="no-referrer"
      @error="wideArt = true"
    />
    <Poster class="art" :row="row"
      ><span v-if="row.season" class="season"
        >第 {{ row.season }} 季</span
      ></Poster
    >
    <span class="copy">
      <span class="line">
        <span class="tag" :class="'tone-' + badge[1]"
          ><GuardIcon :name="badge[2]" :size="14" />{{ badge[0] }}</span
        >
        <input
          v-if="candidate"
          type="checkbox"
          :aria-label="row.name + ' 第 ' + row.season + ' 季'"
          :checked="selected"
          :disabled="disabled"
          @change="emit('toggle')"
        />
      </span>
      <strong class="title">{{ row.name || row.title }}</strong>
      <span v-if="row.year || row.media_id || mode === 'watch'" class="meta">
        {{
          [
            row.year,
            row.media_id
              ? (row.source === "themoviedb" ? "TMDB" : row.source) +
                " " +
                row.media_id
              : "",
            mode === "watch" ? "订阅 #" + row.id : "",
            row.group ? "剧集组 " + row.group : "",
          ]
            .filter(Boolean)
            .join(" · ")
        }}
      </span>
      <template v-if="candidate">
        <span class="count">
          <template v-if="row.waiting">已追平 {{ row.old }} 集</template>
          <template v-else
            >{{ row.old }} <GuardIcon name="arrow" :size="16" />
            {{ row.current }} 集</template
          >
          <span class="next">{{
            row.waiting
              ? "等待第 " + (row.old + 1) + " 集"
              : "从第 " + (row.old + 1) + " 集续订"
          }}</span>
        </span>
        <span v-if="row.waiting" class="reason">{{ row.reason }}</span>
        <span class="meta foot"
          >{{ date || "日期未知" }} 完成 · {{ row.user || "未绑定用户" }}</span
        >
      </template>
      <template v-else-if="mode === 'watch'">
        <span class="count"
          >{{ row.target ? "上次追平" : "已追平" }} {{ row.total }} 集
          <span v-if="row.target" class="next"
            >临时搜至第 {{ row.target }} 集</span
          >
        </span>
        <span class="reason">{{ row.reason }}</span>
        <span class="meta foot">{{ date }} 追平</span>
      </template>
      <span v-else class="reason report">{{ row.detail }}</span>
    </span>
  </component>
</template>
<style scoped>
.series {
  display: flex;
  position: relative;
  isolation: isolate;
  overflow: hidden;
  gap: 15px;
  padding: 12px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.13);
  border-radius: 15px;
  background: rgb(var(--v-theme-surface));
  min-width: 0;
  align-items: flex-start;
  transition:
    border-color 0.16s,
    box-shadow 0.16s;
}
.selectable {
  cursor: pointer;
}
.selectable:hover {
  border-color: rgba(var(--v-theme-primary), 0.65);
  box-shadow: 0 4px 14px rgba(var(--v-theme-on-surface), 0.06);
}
.selected {
  border-color: rgb(var(--v-theme-primary));
  box-shadow: inset 0 0 0 1px rgb(var(--v-theme-primary));
  background:
    linear-gradient(
      rgba(var(--v-theme-primary), 0.045),
      rgba(var(--v-theme-primary), 0.045)
    ),
    rgb(var(--v-theme-surface));
}
.disabled {
  cursor: default;
}
.scene {
  display: none;
}
.art {
  width: 32%;
  max-width: 122px;
  align-self: center;
  border-radius: 10px;
}
.season {
  position: absolute;
  bottom: 7px;
  left: 7px;
  color: white;
  background: rgba(12, 18, 29, 0.78);
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  line-height: 1.6;
  border-radius: 5px;
}
.copy {
  flex: 1;
  align-self: stretch;
  min-width: 0;
  display: flex;
  flex-direction: column;
  overflow-wrap: anywhere;
  line-height: 1.5;
  padding: 2px 1px 2px 0;
}
.line,
.tag,
.count {
  display: flex;
  align-items: center;
  gap: 6px;
}
.line {
  justify-content: space-between;
  min-height: 23px;
}
.tag {
  gap: 3px;
  padding: 2px 8px 2px 5px;
  border-radius: 6px;
  font-weight: 600;
  font-size: 12px;
  line-height: 1.55;
  background: rgba(var(--tone), 0.12);
  color: color-mix(
    in srgb,
    rgb(var(--tone)) 70%,
    rgb(var(--v-theme-on-surface))
  );
}
.tone-primary {
  --tone: var(--v-theme-primary);
}
.tone-success {
  --tone: var(--v-theme-success);
}
.tone-warning {
  --tone: var(--v-theme-warning);
}
.tone-error {
  --tone: var(--v-theme-error);
}
input {
  width: 19px;
  height: 19px;
  appearance: auto;
  accent-color: rgb(var(--v-theme-primary));
  cursor: pointer;
}
.title {
  font-size: 17px;
  font-weight: 650;
  letter-spacing: 0.01em;
  margin: 7px 0 1px;
}
.meta {
  font-size: 12px;
  color: rgba(var(--v-theme-on-surface), 0.66);
}
.count {
  line-height: 1.4;
  flex-wrap: wrap;
  font-size: 15px;
  font-weight: 600;
  gap: 4px;
  margin: 9px 0 1px;
}
.next {
  margin-left: 3px;
  color: rgb(var(--v-theme-primary));
  font-size: 13px;
  font-weight: 500;
}
.reason {
  font-size: 13px;
  margin-top: 5px;
}
.foot {
  margin-top: auto;
  padding-top: 10px;
}
.report {
  margin-top: 10px;
  font-size: 14px;
}
@container (min-width: 640px) {
  .single {
    gap: 21px;
    padding: 16px;
  }
  .single .title {
    font-size: 21px;
  }
  .single .copy {
    max-width: 52%;
  }
  .single .scene {
    display: block;
    position: absolute;
    inset: 0 0 0 auto;
    height: 100%;
    width: 48%;
    object-fit: cover;
    mask-image: linear-gradient(
      90deg,
      transparent 0%,
      rgba(0, 0, 0, 0.12) 20%,
      black 85%
    );
    z-index: -1;
  }
  .single input {
    position: absolute;
    right: 18px;
    top: 18px;
    box-shadow: 0 0 0 4px rgb(var(--v-theme-surface));
    border-radius: 3px;
  }
}
@container (max-width:380px) {
  .series {
    gap: 11px;
    padding: 10px;
  }
  .title {
    font-size: 16px;
  }
  .next {
    margin-left: 0;
  }
  .count {
    font-size: 14px;
  }
}
</style>
