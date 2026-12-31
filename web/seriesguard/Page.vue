<script setup>
import { computed, onMounted, onUnmounted, ref } from "vue";
import GuardHeader from "./GuardHeader.vue";
import GuardIcon from "./GuardIcon.vue";
import SeriesCard from "./SeriesCard.vue";
import Poster from "./Poster.vue";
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
const pageSize = 12;
const noEvidence = computed(() => {
  const scan = state.value?.scan;
  return scan
    ? Math.max(
        0,
        scan.checked - scan.failed - (scan.matched ?? candidates.value.length),
      )
    : 0;
});
function toggle(id) {
  if (busy.value) return;
  selected.value = selected.value.includes(id)
    ? selected.value.filter((value) => value !== id)
    : [...selected.value, id];
}
const visible = computed(() =>
  matches.value.slice((page.value - 1) * pageSize, page.value * pageSize),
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
      Math.max(1, Math.ceil(matches.value.length / pageSize)),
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
  <div class="series-guard">
    <GuardHeader
      :busy="busy"
      @refresh="read"
      @switch="emit('switch')"
      @close="emit('close')"
    />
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
      <nav class="tabs" aria-label="插件页面">
        <button
          v-for="[key, label, icon] in [
            ['scan', '历史恢复', 'history'],
            ['report', '恢复结果', 'list'],
            ['watch', '保护记录', 'shield'],
          ]"
          :key="key"
          :aria-current="tab === key ? 'page' : undefined"
          @click="tab = key"
        >
          <GuardIcon :name="icon" :size="17" />{{ label }}
        </button>
      </nav>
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
        <div class="scan-bar">
          <div>
            <h4>
              {{ scope(state.scope)
              }}<span class="schedule">{{
                state.daily ? "每日 04:10 自动扫描" : "手动扫描"
              }}</span>
            </h4>
            <div class="secondary" v-if="state.scan">
              {{ state.scan.date
              }}<template
                v-if="
                  state.scan.days != null && state.scan.days !== state.scope
                "
              >
                · {{ scope(state.scan.days) }}</template
              >
              · 已核对 {{ state.scan.checked }} 条
              <template v-if="state.scan.version">
                · {{ noEvidence }} 条证据不足</template
              >
              <template v-if="state.scan.failed">
                · {{ state.scan.failed }} 条未核实，请查看日志</template
              >
            </div>
            <div v-else class="secondary">尚未完成扫描</div>
          </div>
          <VBtn
            variant="flat"
            color="primary"
            rounded="lg"
            :disabled="busy || !state.enabled"
            @click="submit('scan')"
            ><GuardIcon name="scan" class="me-2" />立即扫描</VBtn
          >
        </div>
        <p v-if="state.scan && !state.scan.version" class="tip">
          上次结果未检查连载迹象，请重新扫描。
        </p>
        <template v-if="candidates.length">
          <div class="filters">
            <div class="groups">
              <button
                v-for="group in [false, true]"
                :key="String(group)"
                :aria-pressed="waiting === group"
                :disabled="busy"
                @click="showGroup(group)"
              >
                {{ group ? "疑似仍在连载" : "已有新增集数" }}
                <b>{{ group ? pending.length : added.length }}</b>
              </button>
            </div>
            <label v-if="rows.length" class="search">
              <GuardIcon name="search" />
              <input
                type="search"
                placeholder="搜索剧名、用户或媒体 ID"
                aria-label="搜索剧名、用户或媒体 ID"
                v-model="search"
                @input="page = 1"
              />
            </label>
          </div>
          <template v-if="rows.length">
            <p class="tip" v-if="waiting">
              集数尚未增加，请先核实连载情况。确认恢复后会等待下一集。<strong
                v-if="!state.auto"
                >自动保护已关闭，MP 可能再次完成该订阅。</strong
              >
            </p>
            <p class="tip" v-else>
              仅追更本季新增的集数。若之前有意只订部分集数，请勿勾选。
            </p>
            <div class="actions">
              <label class="select-all"
                ><input
                  type="checkbox"
                  :checked="all"
                  :indeterminate="
                    !all && matches.some((r) => selected.includes(r.id))
                  "
                  :disabled="busy || !matches.length"
                  @change="toggleAll"
                />全选匹配项 ({{ matches.length }})</label
              >
              <button
                v-if="selected.length"
                class="clear"
                :disabled="busy"
                @click="selected = []"
              >
                清空选择
              </button>
              <VBtn
                color="primary"
                variant="tonal"
                rounded="lg"
                :disabled="busy || !state.enabled || !chosen.length"
                @click="confirming = true"
                >恢复所选 ({{ chosen.length }})</VBtn
              >
            </div>
            <div class="series-grid">
              <SeriesCard
                v-for="r in visible"
                :key="r.id"
                mode="scan"
                :row="r"
                :selected="selected.includes(r.id)"
                :disabled="busy"
                :single="matches.length === 1"
                @toggle="toggle(r.id)"
              />
            </div>
            <VPagination
              v-if="matches.length > pageSize"
              v-model="page"
              :length="Math.ceil(matches.length / pageSize)"
              :total-visible="5"
              density="compact"
              class="mt-4"
            />
            <p v-if="!matches.length" class="empty">没有匹配的记录</p>
          </template>
          <p v-else class="empty">此分类暂无候选</p>
        </template>
        <div v-else-if="!busy" class="empty">
          <GuardIcon name="history" :size="34" />
          <strong>{{
            state.scan ? "当前没有待恢复的订阅" : "扫描已完成的剧集订阅"
          }}</strong>
          {{
            state.scan
              ? "有新增集数或连载迹象时，候选将显示在这里。"
              : "扫描仅生成候选列表，勾选并确认后才会恢复订阅。"
          }}
        </div>
      </template>
      <template v-else-if="tab === 'report'">
        <template v-if="state.report">
          <h4>
            上次恢复<span class="schedule">{{ state.report.date }}</span>
          </h4>
          <div class="secondary mb-4">
            {{
              ["已恢复", "跳过", "失败"]
                .map(
                  (status) =>
                    status +
                    " " +
                    state.report.rows.filter((row) => row.status === status)
                      .length,
                )
                .join(" · ")
            }}
          </div>
          <div class="series-grid">
            <SeriesCard
              v-for="r in state.report.rows"
              :key="r.id"
              :row="r"
              mode="report"
              :single="state.report.rows.length === 1"
            />
          </div>
        </template>
        <div v-else-if="!busy" class="empty">
          <GuardIcon name="list" :size="34" /><strong>尚未执行恢复</strong
          >在历史恢复中勾选剧集并确认后，可在此查看每部剧的恢复结果。
        </div>
      </template>
      <template v-else>
        <h4>暂缓完成 · {{ state.watches.length }}</h4>
        <p class="secondary mb-4">
          观察期结束后由 MP 下次检查决定是否完成。长期保留的订阅需手动移出名单。
        </p>
        <div class="series-grid">
          <SeriesCard
            v-for="r in state.watches"
            :key="r.title"
            :row="r"
            mode="watch"
            :single="state.watches.length === 1"
          />
        </div>
        <div v-if="!state.watches.length" class="empty">
          <GuardIcon name="shield" :size="34" /><strong
            >暂无暂缓完成的订阅</strong
          >
        </div>
      </template>
      <VDialog v-model="confirming" max-width="480">
        <VCard class="pa-5">
          <h3>确认恢复 {{ chosen.length }} 条订阅？</h3>
          <p class="text-body-2 my-3">
            保留原历史，沿用历史中的站点和过滤规则。
            <template v-if="waiting">
              这些剧集的数据源暂未增加集数。
              {{
                state.auto
                  ? "追平后按 " +
                    state.days +
                    " 天观察期保护，确认完结可提前放行。"
                  : "自动保护已关闭，MP 可能再次完成该订阅。"
              }}
            </template>
            <template v-if="state.auto && state.ahead"
              >追平后会为下一批预留搜索集数。</template
            >
            MoviePilot 可能自动搜索并下载新增集数。
          </p>
          <div style="max-height: 40vh; overflow: auto">
            <div class="confirm-row" v-for="r in chosen" :key="r.id">
              <Poster :row="r" style="width: 42px" />
              <div>
                <strong>{{ r.name }} · 第 {{ r.season }} 季</strong>
                <div class="secondary">
                  {{ r.user || "未绑定用户" }} ·
                  {{
                    waiting
                      ? "等待第 " + (r.old + 1) + " 集"
                      : "从第 " + (r.old + 1) + " 集开始"
                  }}
                </div>
              </div>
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
  padding: 22px 24px 26px;
  container-type: inline-size;
  font-size: 14px;
  --divider: rgba(var(--v-theme-on-surface), 0.13);
}
.tabs,
.tabs button,
.groups,
.groups button,
.filters,
.scan-bar,
.actions,
.select-all,
.search,
.confirm-row {
  display: flex;
  align-items: center;
}
.tabs {
  gap: 26px;
  border-bottom: 1px solid var(--divider);
  margin: 12px 0 20px;
}
button {
  color: inherit;
  font: inherit;
  cursor: pointer;
}
button:disabled {
  cursor: default;
}
.tabs button {
  padding: 12px 3px;
  gap: 7px;
  border-bottom: 3px solid transparent;
  color: rgba(var(--v-theme-on-surface), 0.72);
}
.tabs [aria-current] {
  color: rgb(var(--v-theme-primary));
  font-weight: 600;
  border-color: currentColor;
}
.scan-bar,
.filters,
.actions {
  gap: 12px;
  justify-content: space-between;
}
.scan-bar {
  margin-bottom: 20px;
  align-items: flex-start;
}
h4 {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 16px;
  line-height: 1.5;
}
.schedule,
.secondary,
.tip,
.empty {
  color: rgba(var(--v-theme-on-surface), 0.68);
  font-size: 13px;
  font-weight: 400;
  line-height: 1.6;
}
.schedule {
  padding-left: 10px;
  border-left: 1px solid var(--divider);
  line-height: 1.2;
}
.secondary {
  margin-top: 4px;
}
.filters {
  flex-wrap: wrap;
}
.groups {
  padding: 4px;
  gap: 3px;
  border-radius: 11px;
  background: rgba(var(--v-theme-on-surface), 0.055);
}
.groups button {
  border-radius: 8px;
  justify-content: center;
  gap: 7px;
  padding: 6px 12px;
  line-height: 1.5;
}
.groups b {
  min-width: 21px;
  padding: 0 5px;
  font-size: 12px;
  line-height: 20px;
  border-radius: 6px;
  background: rgba(var(--v-theme-on-surface), 0.075);
}
.groups [aria-pressed="true"] {
  font-weight: 600;
  background: rgb(var(--v-theme-surface));
  color: rgb(var(--v-theme-primary));
  box-shadow: 0 1px 4px rgba(10, 20, 35, 0.12);
}
.groups [aria-pressed="true"] b {
  background: rgba(var(--v-theme-primary), 0.1);
}
.search {
  flex: 1;
  max-width: 370px;
  min-width: 220px;
  border: 1px solid var(--divider);
  border-radius: 10px;
  gap: 9px;
  padding: 0 12px;
  color: rgba(var(--v-theme-on-surface), 0.68);
}
.search:focus-within {
  border-color: rgb(var(--v-theme-primary));
}
.search input {
  height: 39px;
  min-width: 0;
  flex: 1;
  outline: 0;
  color: rgb(var(--v-theme-on-surface));
  font: inherit;
}
.search input::placeholder {
  color: rgba(var(--v-theme-on-surface), 0.6);
}
.tip {
  margin: 10px 0;
}
.actions {
  margin: 14px 0;
  flex-wrap: wrap;
}
.select-all {
  cursor: pointer;
  gap: 8px;
  min-height: 36px;
}
.select-all input {
  appearance: auto;
  width: 17px;
  height: 17px;
  accent-color: rgb(var(--v-theme-primary));
  cursor: pointer;
}
.clear {
  font-size: 13px;
  color: rgb(var(--v-theme-primary));
}
.actions :deep(.v-btn) {
  margin-left: auto;
}
.series-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 338px), 1fr));
  gap: 15px;
}
.confirm-row {
  gap: 12px;
  padding: 10px 0;
  border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.1);
  overflow-wrap: anywhere;
  font-size: 14px;
}
.empty {
  display: grid;
  justify-items: center;
  text-align: center;
  gap: 6px;
  padding: 44px 14px;
}
.empty strong {
  font-size: 16px;
  color: rgb(var(--v-theme-on-surface));
  margin: 7px 0 1px;
}
.empty svg {
  color: rgb(var(--v-theme-primary));
}
@container (max-width: 600px) {
  .tabs {
    justify-content: space-between;
    gap: 0;
    margin: 6px 0 15px;
  }
  .tabs button {
    padding: 11px 1px;
    gap: 4px;
  }
  .scan-bar {
    margin-bottom: 14px;
  }
  .groups,
  .search {
    width: 100%;
    max-width: none;
    min-width: 0;
    flex: auto;
  }
  .groups button {
    flex: 1;
    padding: 6px 3px;
    gap: 5px;
  }
  .actions {
    gap: 8px;
    margin: 9px 0 13px;
  }
  .series-grid {
    gap: 12px;
  }
  .secondary {
    font-size: 12px;
  }
  .schedule {
    font-size: 12px;
  }
}
@container (max-width: 336px) {
  .tabs svg {
    display: none;
  }
  .actions .clear {
    order: 3;
    width: 100%;
    text-align: left;
  }
  .groups button {
    font-size: 13px;
  }
  .actions :deep(.v-btn) {
    padding-inline: 9px;
  }
}
@media (max-width: 680px) {
  .series-guard {
    padding: 14px;
  }
}
</style>
