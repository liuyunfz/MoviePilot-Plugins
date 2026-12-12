<script setup>
import { ref } from "vue";
defineProps({ row: Object });
const failed = ref(false);
const titles = {
  block: "下载拦截",
  download: "已添加下载",
  import: "规则导入",
};
const colors = { block: "warning", download: "success", import: "info" };
</script>
<template>
  <VCard variant="outlined" class="record">
    <div class="art">
      <img
        v-if="row.poster && !failed"
        :src="row.poster"
        alt=""
        loading="lazy"
        @error="failed = true"
      />
      <VIcon
        v-else
        size="32"
        :icon="
          row.kind === 'import'
            ? 'mdi-book-open-outline'
            : row.media_type === '电视剧'
              ? 'mdi-television-classic'
              : 'mdi-movie-outline'
        "
      />
    </div>
    <div class="body">
      <div class="d-flex align-center flex-wrap ga-2">
        <VChip :color="colors[row.kind]" size="x-small">{{
          titles[row.kind]
        }}</VChip>
        <small>{{ new Date(row.time * 1000).toLocaleString() }}</small>
      </div>
      <strong>{{ row.title }} {{ row.year }} {{ row.episode }}</strong>
      <template v-if="row.kind === 'import'">
        <div>规则库 {{ row.reason }} · {{ row.changes.length }} 个官组</div>
        <details>
          <summary>导入明细</summary>
          <div v-for="c in row.changes" :key="c.name">
            {{ c.name }} · {{ c.action === "可更新" ? "更新" : "新增" }}
          </div>
        </details>
      </template>
      <template v-else>
        <div>
          {{ row.site }} · {{ row.members.join(" / ") }} ·
          {{ row.groups.join("、") }}
        </div>
        <div v-if="row.kind === 'block'">
          {{ row.reason }} · 允许 {{ row.allowed }}
          <span v-if="row.count > 1">× {{ row.count }}</span>
        </div>
        <div v-if="row.fill">订阅填充 · {{ row.fill }}</div>
        <details>
          <summary>种子详情</summary>
          <div>{{ row.torrent }}</div>
          <small>匹配依据 · {{ row.basis }}</small>
        </details>
      </template>
    </div>
  </VCard>
</template>
<style scoped>
.record {
  display: flex;
  min-width: 0;
  align-items: stretch;
}
.art {
  width: 76px;
  flex: none;
  min-height: 106px;
  background: rgba(var(--v-theme-primary), 0.08);
  display: grid;
  place-items: center;
  color: rgb(var(--v-theme-primary));
  position: relative;
}
.art img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  position: absolute;
}
.body {
  padding: 12px;
  min-width: 0;
  font-size: 0.82rem;
  line-height: 1.55;
  overflow-wrap: anywhere;
}
.body strong {
  font-size: 1rem;
  display: block;
  margin: 3px 0;
}
.body small,
summary {
  opacity: 0.74;
}
summary {
  cursor: pointer;
}
</style>
