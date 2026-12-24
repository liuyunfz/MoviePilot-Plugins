<script setup>
import { computed, onMounted, onUnmounted, ref } from "vue";
const props = defineProps(["api"]);
const emit = defineEmits(["close", "switch"]);
const path = "plugin/SeriesGuard/";
const state = ref(null),
  error = ref(""),
  sending = ref(false),
  confirming = ref(false);
const tab = ref("scan"),
  search = ref(""),
  selected = ref([]),
  page = ref(1);
const busy = computed(() => sending.value || !!state.value?.progress?.action);
const waiting = ref(false);
const candidates = computed(() => state.value?.scan?.rows || []);
const pending = computed(() => candidates.value.filter((r) => r.waiting));
const added = computed(() => candidates.value.filter((r) => !r.waiting));
const rows = computed(() => (waiting.value ? pending.value : added.value));
function showGroup(value) {
  if (waiting.value === value) return;
  reset();
  waiting.value = value;
}
const matches = computed(() =>
  rows.value.filter((row) =>
    [row.name, row.user, row.media_id].some((v) =>
      String(v || "")
        .toLowerCase()
        .includes((search.value || "").trim().toLowerCase()),
    ),
  ),
);
const chosen = computed(() =>
  rows.value.filter((r) => selected.value.includes(r.id)),
);
const all = computed(
  () =>
    matches.value.length > 0 &&
    matches.value.every((r) => selected.value.includes(r.id)),
);
const visible = computed(() =>
  matches.value.slice((page.value - 1) * 10, page.value * 10),
);
const scope = (n) => (n ? "近 " + n + " 天" : "全部历史");
let timer,
  closed = false;
function toggleAll() {
  const ids = new Set(matches.value.map((r) => r.id));
  selected.value = all.value
    ? selected.value.filter((id) => !ids.has(id))
    : [...new Set([...selected.value, ...ids])];
}
function reset() {
  selected.value = [];
  search.value = "";
  page.value = 1;
}
function problem(e) {
  error.value = e.response?.data?.detail || e.message || "请求失败，请重新载入";
}
async function poll() {
  try {
    const progress = await props.api.get(path + "progress");
    if (closed) return;
    if (!progress.action) return read();
    state.value.progress = progress;
    timer = setTimeout(poll, 2000);
  } catch (e) {
    problem(e);
  }
}
async function read() {
  clearTimeout(timer);
  error.value = "";
  try {
    const data = await props.api.get(path + "view");
    if (closed) return;
    if (data.scan?.revision !== state.value?.scan?.revision) {
      reset();
      waiting.value =
        data.scan?.rows?.length > 0 && data.scan.rows.every((r) => r.waiting);
    } else if (data.scan) {
      const ids = new Set(data.scan.rows.map((r) => r.id));
      selected.value = selected.value.filter((id) => ids.has(id));
    }
    if (data.progress.action) timer = setTimeout(poll, 2000);
    state.value = data;
    if (!rows.value.length && candidates.value.length)
      showGroup(!waiting.value);
    page.value = Math.min(
      page.value,
      Math.max(1, Math.ceil(matches.value.length / 10)),
    );
  } catch (e) {
    problem(e);
  }
}
async function submit(action) {
  if (busy.value) return;
  confirming.value = false;
  sending.value = true;
  error.value = "";
  try {
    const body =
      action === "restore"
        ? {
            revision: state.value.scan.revision,
            ids: selected.value.slice(),
            waiting: waiting.value,
          }
        : {};
    await props.api.post(path + action, body);
    reset();
    tab.value = action === "restore" ? "report" : "scan";
    await read();
  } catch (e) {
    problem(e);
  } finally {
    sending.value = false;
  }
}
onMounted(read);
onUnmounted(() => {
  closed = true;
  clearTimeout(timer);
});
</script>

<template>
  <div class="series-guard pa-4">
    <header class="d-flex align-center ga-2">
      <h3>连载订阅保护</h3>
      <VSpacer />
      <VBtn size="small" variant="text" :disabled="busy" @click="read"
        >刷新</VBtn
      >
      <VBtn size="small" variant="text" @click="emit('switch')">设置</VBtn>
      <VBtn
        icon
        size="small"
        variant="text"
        aria-label="关闭"
        @click="emit('close')"
        ><span style="font-size: 22px">×</span></VBtn
      >
    </header>
    <VAlert v-if="error" type="error" class="my-3" variant="tonal"
      >{{ error }}
      <VBtn
        size="small"
        variant="text"
        @click="
          error = '';
          read();
        "
        >重新载入</VBtn
      ></VAlert
    >
    <VProgressLinear v-if="!state && !error" indeterminate />
    <template v-if="state">
      <VTabs v-model="tab" color="primary" density="compact" class="mb-4">
        <VTab value="scan">历史恢复</VTab><VTab value="report">恢复结果</VTab
        ><VTab value="watch">保护记录</VTab>
      </VTabs>
      <VAlert
        v-if="state.warning || !state.enabled"
        type="warning"
        variant="tonal"
        class="mb-4"
        >{{ state.warning || "请先到设置中启用插件。" }}</VAlert
      >
      <div v-if="state.progress.action" class="mb-4" role="status">
        正在{{ state.progress.action }} · {{ state.progress.done }} /
        {{ state.progress.total }}，可关闭页面
        <VProgressLinear
          color="primary"
          class="mt-2"
          :indeterminate="!state.progress.total"
          :model-value="
            (100 * state.progress.done) / (state.progress.total || 1)
          "
        />
      </div>
      <template v-if="tab === 'scan'">
        <div class="bar">
          <div>
            <h3>历史候选 · {{ candidates.length }}</h3>
            <div class="text-caption text-medium-emphasis">
              {{ scope(state.scope) }} ·
              {{ state.daily ? "每日 04:10 自动扫描" : "手动扫描" }}
            </div>
          </div>
          <VBtn
            color="primary"
            variant="tonal"
            :disabled="busy || !state.enabled"
            @click="submit('scan')"
            >立即扫描</VBtn
          >
        </div>
        <div class="text-body-2 mt-3 mb-4">
          <template v-if="state.scan">
            {{ state.scan.date }} 核对{{ scope(state.scan.days) }}中的
            {{ state.scan.checked }} 条订阅<span v-if="state.scan.failed"
              >，{{ state.scan.failed }} 条未核实，可查看日志</span
            >。
          </template>
          <template v-else>尚未完成扫描。可随时刷新查看进度。</template>
          <template v-if="state.scan && !state.scan.version"
            >上次结果未检查连载迹象，请重新扫描。</template
          >
          <template v-else-if="state.scan">
            {{
              Math.max(
                0,
                state.scan.checked -
                  state.scan.failed -
                  (state.scan.matched ?? candidates.length),
              )
            }}
            条证据不足。
          </template>
        </div>
        <div v-if="candidates.length" class="d-flex flex-wrap ga-2 mb-3">
          <VBtn
            v-for="group in [false, true]"
            :key="String(group)"
            size="small"
            :variant="waiting === group ? 'flat' : 'outlined'"
            color="primary"
            :aria-pressed="waiting === group"
            :disabled="busy"
            @click="showGroup(group)"
          >
            {{ group ? "疑似仍在连载" : "已有新增集数" }} ({{
              group ? pending.length : added.length
            }})
          </VBtn>
        </div>
        <VAlert
          v-if="waiting && rows.length"
          type="warning"
          variant="tonal"
          density="compact"
          class="mb-3 text-body-2"
          :icon="false"
        >
          <span class="text-high-emphasis"
            >集数尚未增加。确认后从下一集开始追更。请核实节目仍在更新。</span
          >
          <template v-if="!state.auto"
            >当前未开启自动保护，MP 可能再次完成该订阅。</template
          >
        </VAlert>
        <p v-else-if="rows.length" class="mb-3 text-body-2">
          仅恢复本季新增集数。若当时有意只订部分集数，请勿勾选。
        </p>
        <template v-if="rows.length">
          <VTextField
            v-model="search"
            density="compact"
            label="搜索剧名、用户或媒体 ID"
            clearable
            hide-details
            @update:model-value="
              search = $event || '';
              page = 1;
            "
          />
          <div class="bar mt-2">
            <label class="select-all"
              ><input
                type="checkbox"
                :checked="all"
                :disabled="busy || !matches.length"
                @change="toggleAll"
              />全选匹配项 ({{ matches.length }})</label
            >
            <VBtn
              color="primary"
              :disabled="busy || !state.enabled || !chosen.length"
              @click="confirming = true"
              >恢复所选 ({{ chosen.length }})</VBtn
            >
          </div>
          <div class="text-caption text-medium-emphasis" v-if="selected.length">
            跨页保留选择 · <button @click="selected = []">清空选择</button>
          </div>
          <label
            v-for="r in visible"
            :key="r.id"
            class="candidate"
            :class="{ chosen: selected.includes(r.id) }"
          >
            <input
              type="checkbox"
              v-model="selected"
              :value="r.id"
              :disabled="busy"
              :aria-label="r.name + ' 第 ' + r.season + ' 季'"
            />
            <div class="detail">
              <strong
                >{{ r.name }} {{ r.year ? "(" + r.year + ")" : "" }} · 第
                {{ r.season }} 季</strong
              >
              <div class="text-caption text-medium-emphasis">
                {{ r.date?.slice(0, 10) || "日期未知" }} 完成 ·
                {{ r.user || "未绑定用户" }} ·
                {{ r.source === "themoviedb" ? "TMDB" : r.source }} #{{
                  r.media_id
                }}
                {{ r.group ? "· 剧集组 " + r.group : "" }}
              </div>
              <div v-if="r.waiting" class="text-caption mt-1">
                {{ r.reason }}
              </div>
            </div>
            <div class="counts">
              <strong v-if="r.waiting">已追平 {{ r.old }} 集</strong>
              <strong v-else>{{ r.old }} → {{ r.current }} 集</strong>
              <div class="text-caption">
                {{
                  r.waiting
                    ? "等待第 " + (r.old + 1) + " 集"
                    : "从第 " + (r.old + 1) + " 集续订"
                }}
              </div>
            </div>
          </label>
          <VPagination
            v-if="matches.length > 10"
            v-model="page"
            :length="Math.ceil(matches.length / 10)"
            :total-visible="5"
            density="compact"
            class="mt-3"
          />
          <p v-if="!matches.length" class="empty">没有匹配的记录</p>
        </template>
        <div v-else-if="!busy && state.scan" class="empty">
          {{ candidates.length ? "此分类暂无候选" : "当前没有待恢复的订阅" }}
        </div>
      </template>
      <template v-else-if="tab === 'report'">
        <template v-if="state.report">
          <h4>上次恢复 · {{ state.report.date }}</h4>
          <div class="result" v-for="r in state.report.rows" :key="r.id">
            <VChip
              size="small"
              :color="
                r.status === '已恢复'
                  ? 'success'
                  : r.status === '跳过'
                    ? 'warning'
                    : 'error'
              "
              >{{ r.status }}</VChip
            >
            <div class="detail">
              <strong>{{ r.name }} · 第 {{ r.season }} 季</strong>
              <div class="text-body-2">{{ r.detail }}</div>
            </div>
          </div>
        </template>
        <p v-else-if="!busy" class="empty">尚未执行恢复</p>
      </template>
      <template v-else>
        <p class="text-body-2 mb-2">
          显示上次暂缓完成的判断。观察期结束后由 MP 下次检查决定是否完成。
        </p>
        <div class="result" v-for="r in state.watches" :key="r.title">
          <div class="detail">
            <strong>{{ r.title }}</strong>
            <div class="text-body-2">
              {{ new Date(r.since * 1000).toLocaleDateString() }} 追平
              {{ r.total }} 集 · {{ r.reason }}
            </div>
          </div>
        </div>
        <p v-if="!state.watches.length" class="empty">暂无暂缓完成的订阅</p>
      </template>
      <VDialog v-model="confirming" max-width="480">
        <VCard class="pa-5">
          <h3>确认恢复 {{ chosen.length }} 条订阅？</h3>
          <p class="text-body-2 my-3">
            保留原历史，沿用历史中的站点和过滤规则。
            <template v-if="waiting">
              这些剧集当前没有新增集数，恢复后等待下一集。
              {{
                state.auto
                  ? "追平后按 " +
                    state.days +
                    " 天观察期保护，确认完结可提前放行。"
                  : "自动保护已关闭，MP 可能再次完成该订阅。"
              }}
            </template>
            MoviePilot 可能自动搜索并下载新增集数。
          </p>
          <div style="max-height: 40vh; overflow: auto">
            <div class="py-1" v-for="r in chosen" :key="r.id">
              {{ r.name }} · 第 {{ r.season }} 季 ·
              {{ r.user || "未绑定用户" }} ·
              {{
                waiting
                  ? "等待第 " + (r.old + 1) + " 集"
                  : "从第 " + (r.old + 1) + " 集开始"
              }}
            </div>
          </div>
          <div class="d-flex justify-end ga-2 mt-4">
            <VBtn variant="text" @click="confirming = false">取消</VBtn>
            <VBtn
              color="primary"
              :disabled="busy || !chosen.length"
              @click="submit('restore')"
              >确认恢复</VBtn
            >
          </div>
        </VCard>
      </VDialog>
    </template>
  </div>
</template>
<style scoped>
.series-guard {
  font-size: 14px;
}
.bar,
.candidate,
.result {
  display: flex;
  align-items: center;
  gap: 12px;
}
.bar {
  justify-content: space-between;
  flex-wrap: wrap;
}
.candidate,
.result {
  border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.1);
  padding: 14px 4px;
}
.candidate {
  cursor: pointer;
}
.candidate:hover,
.chosen {
  background: rgba(var(--v-theme-primary), 0.06);
}
.series-guard input[type="checkbox"] {
  appearance: auto;
  width: 18px;
  height: 18px;
  flex-shrink: 0;
  margin: 0 6px;
  accent-color: rgb(var(--v-theme-primary));
  cursor: pointer;
}
.select-all {
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  min-height: 40px;
}
.detail {
  min-width: 0;
  overflow-wrap: anywhere;
  flex: 1;
}
.counts {
  text-align: right;
  color: rgb(var(--v-theme-primary));
  white-space: nowrap;
}
.empty {
  padding: 36px 0;
  text-align: center;
  opacity: 0.7;
}
@media (max-width: 480px) {
  .candidate {
    gap: 5px;
  }
  .bar {
    gap: 6px;
  }
  .counts {
    font-size: 13px;
  }
}
</style>
