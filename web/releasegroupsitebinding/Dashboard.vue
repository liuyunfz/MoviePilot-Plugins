<script setup>
import { computed, onMounted, ref } from "vue";
import ImportDialog from "./ImportDialog.vue";
import RecordCard from "./RecordCard.vue";
const props = defineProps({ api: Object, mode: String, initialConfig: Object });
const emit = defineEmits(["close", "switch"]);
const state = ref(null),
  draft = ref(null),
  busy = ref(false),
  error = ref(""),
  message = ref("");
const dialog = ref(false),
  cleanup = ref(null),
  undo = ref(null),
  remove = ref(null),
  filter = ref("all");
const sample = ref({ title: "", team: "", site: null }),
  verdict = ref(null);
const dirty = computed(
  () =>
    draft.value &&
    JSON.stringify(draft.value) !== JSON.stringify(state.value.config),
);
const siteList = computed(
  () => state.value?.sites.filter((s) => s.active) || [],
);
const filtered = computed(() =>
  (state.value?.history || []).filter(
    (r) =>
      filter.value === "all" ||
      (filter.value === "fill" ? !!r.fill : r.kind === filter.value),
  ),
);
const filters = [
  ["all", "全部"],
  ["block", "下载拦截"],
  ["download", "已添加下载"],
  ["fill", "订阅填充"],
  ["import", "规则导入"],
];
const path = "plugin/ReleaseGroupSiteBinding";
const post = (op, fields = {}) =>
  props.api.post(path + "/action", { op, ...fields });
const siteName = (id) =>
  state.value.sites.find((x) => x.id === id)?.name || "#" + id;
async function read() {
  const data = await props.api.get(path + "/view");
  state.value = data;
  memberText.value = {};
  draft.value = JSON.parse(JSON.stringify(data.config));
}
async function run(fn) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  message.value = "";
  try {
    await fn();
  } catch (e) {
    error.value =
      e.response?.data?.detail || e.message || "操作失败，请刷新重试";
  } finally {
    busy.value = false;
  }
}
function add() {
  const uid =
    globalThis.crypto?.randomUUID?.() ||
    Date.now().toString(36) + Math.random().toString(36).slice(2);
  draft.value.groups.push({
    id: "local_" + uid,
    name: "",
    members: [],
    enabled: false,
    sites: [],
  });
}
async function save() {
  await post("save", {
    revision: state.value.config.revision,
    config: draft.value,
  });
  await read();
  message.value = "设置已保存";
}
async function imported(changes) {
  dialog.value = false;
  await run(async () => {
    await read();
    const added = changes.filter((c) => c.action === "新增").length;
    message.value =
      "已新增 " + added + " 个官组，更新 " + (changes.length - added) + " 个";
  });
}
const memberText = ref({});
function editMembers(group, value) {
  memberText.value[group.id] = value;
  group.members = splitMembers(value);
}
function splitMembers(value) {
  return String(value || "")
    .split(/[,，、\n]+/)
    .map((x) => x.trim())
    .filter(Boolean);
}
function cleanArgs() {
  return { days: draft.value.days, limit: draft.value.limit };
}
onMounted(() => run(read));
</script>
<template>
  <div class="binding pa-4">
    <header class="d-flex align-center ga-2 mb-4">
      <VIcon icon="mdi-source-branch" />
      <h2>官组站点绑定</h2>
      <VSpacer /><VBtn
        size="small"
        variant="text"
        :disabled="busy || dirty"
        @click="emit('switch')"
        >{{ mode === "config" ? "处理记录" : "设置" }}</VBtn
      >
      <VBtn
        icon="mdi-close"
        variant="text"
        aria-label="关闭"
        @click="emit('close')"
      />
    </header>
    <VAlert v-if="error" type="error" class="mb-3"
      >{{ error }}
      <VBtn size="small" variant="text" @click="run(read)"
        >重新载入</VBtn
      ></VAlert
    >
    <VAlert v-if="message" type="success" class="mb-3">{{ message }}</VAlert>
    <VAlert v-if="state?.warning" type="warning" class="mb-3">{{
      state.warning
    }}</VAlert>
    <VProgressLinear v-if="busy" indeterminate />
    <template v-if="draft && mode === 'config'">
      <VCard variant="outlined" class="pa-4 mb-4">
        <VSwitch
          v-model="draft.enabled"
          color="primary"
          label="启用官组下载限制"
          hide-details
        />
        <VSwitch
          v-model="draft.autofill"
          color="primary"
          label="识别官组后自动填充订阅站点"
          hide-details
        />
        <small
          >成功添加订阅下载后填入整组站点；已有手动选择的订阅会跳过。</small
        >
      </VCard>
      <div class="toolbar">
        <h3>官组与站点</h3>
        <VSpacer />
        <VBtn
          size="small"
          variant="tonal"
          :disabled="busy || dirty"
          @click="dialog = true"
          >同步仓库站点规则</VBtn
        >
        <VBtn size="small" variant="text" @click="add">新建官组</VBtn>
      </div>
      <small v-if="dirty">保存当前编辑后可同步仓库规则。</small>
      <div v-if="!draft.groups.length" class="empty">
        从仓库选择官组，或新建自己的分类。
      </div>
      <VCard
        v-for="g in draft.groups"
        :key="g.id"
        variant="outlined"
        class="pa-4 my-3"
      >
        <div class="toolbar">
          <VChip size="small">{{
            g.enabled
              ? "绑定已启用"
              : g.sites.length
                ? "绑定已停用"
                : "待绑定站点"
          }}</VChip>
          <VSpacer /><VBtn
            icon="mdi-delete-outline"
            size="small"
            variant="text"
            aria-label="移除分类"
            @click="remove = g"
          />
        </div>
        <div class="pair">
          <VTextField v-model="g.name" label="分类名称" hide-details="auto" />
          <VTextField
            :model-value="memberText[g.id] ?? g.members.join(', ')"
            label="成员名（逗号分隔）"
            hide-details="auto"
            @update:model-value="editMembers(g, $event)"
          />
        </div>
        <VSelect
          v-model="g.sites"
          :items="
            state.sites
              .filter((s) => s.active || g.sites.includes(s.id))
              .concat(
                g.sites
                  .filter((id) => !state.sites.some((s) => s.id === id))
                  .map((id) => ({ id, name: '#' + id, active: false })),
              )
          "
          :item-title="(s) => s.name + (s.active ? '' : '（失效）')"
          item-value="id"
          label="允许下载的站点"
          multiple
          chips
          closable-chips
          hide-details="auto"
        />
        <VSwitch
          v-model="g.enabled"
          color="primary"
          label="启用此绑定"
          hide-details
        />
      </VCard>
      <VCard variant="outlined" class="pa-4 my-4"
        ><h3>试匹配</h3>
        <VTextField
          v-model="sample.title"
          label="种子标题"
          hide-details="auto"
        />
        <div class="pair">
          <VTextField
            v-model="sample.team"
            label="已识别制作组（可选）"
            hide-details="auto"
          />
          <VSelect
            v-model="sample.site"
            :items="siteList"
            item-title="name"
            item-value="id"
            label="来源站点"
            hide-details="auto"
            clearable
          />
        </div>
        <VBtn
          size="small"
          variant="tonal"
          :disabled="busy"
          @click="
            run(async () => {
              verdict = await post('preview', { ...sample, config: draft });
            })
          "
          >测试当前规则</VBtn
        >
        <VAlert
          v-if="verdict"
          :type="verdict.denied ? 'warning' : 'info'"
          class="mt-2"
          >{{ verdict.denied ? "跳过" : "放行" }} · {{ verdict.reason }}
          <span v-if="verdict.groups.length">
            · {{ verdict.basis }}：{{ verdict.members.join("、") }}（{{
              verdict.names.join("、")
            }}） · 允许 {{ verdict.site_names }}</span
          ></VAlert
        >
      </VCard>
      <VCard variant="outlined" class="pa-4"
        ><h3>记录保留</h3>
        <div class="pair">
          <VTextField
            v-model.number="draft.days"
            type="number"
            label="保留天数"
            min="1"
            max="365"
            hide-details="auto"
          />
          <VTextField
            v-model.number="draft.limit"
            type="number"
            label="最多记录数"
            min="1"
            max="5000"
            hide-details="auto"
          />
        </div>
        <VBtn
          size="small"
          variant="text"
          :disabled="busy"
          @click="
            run(async () => {
              cleanup = (await post('clean_preview', cleanArgs())).count;
            })
          "
          >立即清理</VBtn
        >
      </VCard>
      <div class="toolbar mt-4">
        <VSpacer /><VBtn
          color="primary"
          variant="flat"
          :disabled="busy || !dirty"
          @click="run(save)"
          >保存设置</VBtn
        >
      </div>
    </template>
    <template v-else-if="state">
      <div class="toolbar mb-3">
        <h3>处理记录</h3>
        <VSpacer /><VBtn
          size="small"
          variant="text"
          :disabled="busy"
          @click="run(read)"
          >刷新</VBtn
        >
      </div>
      <div class="toolbar mb-4">
        <VChip
          v-for="f in filters"
          :key="f[0]"
          :color="filter === f[0] ? 'primary' : undefined"
          @click="filter = f[0]"
          >{{ f[1] }}</VChip
        >
      </div>
      <div v-if="!filtered.length" class="empty">
        暂无{{
          filter === "all" ? "处理" : filters.find((f) => f[0] === filter)?.[1]
        }}记录
      </div>
      <div class="records">
        <RecordCard v-for="row in filtered" :key="row.id" :row="row" />
      </div>
      <details class="mt-5">
        <summary>已填充订阅（{{ state.filled.length }}）</summary>
        <div v-for="f in state.filled" :key="f.id" class="toolbar py-2">
          <strong
            >{{ f.name }} {{ f.season != null ? "S" + f.season : "" }}</strong
          >
          {{ f.target.map(siteName).join("、") }}<VSpacer /><VBtn
            size="small"
            variant="text"
            :disabled="busy || !f.can_undo"
            @click="undo = f"
            >{{ f.can_undo ? "撤销填充" : "站点已变更" }}</VBtn
          >
        </div>
      </details>
    </template>
    <ImportDialog
      v-if="dialog"
      :api="api"
      :sites="state.sites"
      :revision="state.config.revision"
      @close="dialog = false"
      @imported="imported"
    />
    <VDialog
      :model-value="cleanup !== null || !!undo || !!remove"
      max-width="440"
      @update:model-value="
        (v) => {
          if (!v) {
            cleanup = null;
            undo = null;
            remove = null;
          }
        }
      "
    >
      <VCard class="pa-4"
        ><h3>
          {{ undo ? "撤销订阅站点填充" : remove ? "移除官组" : "清理处理记录" }}
        </h3>
        <p class="my-3">
          {{
            undo
              ? "恢复「" + undo.name + "」填充前的站点选择？"
              : remove
                ? "移除「" +
                  (remove.name || "未命名") +
                  "」及其绑定？保存设置后生效。"
                : "按当前策略将移除 " + (cleanup ?? 0) + " 条展示记录。"
          }}
        </p>
        <div class="toolbar">
          <VSpacer /><VBtn
            variant="text"
            @click="
              cleanup = null;
              undo = null;
              remove = null;
            "
            >取消</VBtn
          >
          <VBtn
            color="primary"
            @click="
              run(async () => {
                if (remove) {
                  draft.groups = draft.groups.filter((g) => g.id !== remove.id);
                  remove = null;
                } else if (undo) {
                  await post('undo', { id: undo.id });
                  undo = null;
                  await read();
                  message = '已恢复订阅站点';
                } else {
                  const r = await post('clean', cleanArgs());
                  cleanup = null;
                  message = '已清理 ' + r.count + ' 条记录';
                }
              })
            "
            >确认</VBtn
          >
        </div>
      </VCard>
    </VDialog>
  </div>
</template>
<style scoped>
.binding {
  max-width: 100%;
  color: rgb(var(--v-theme-on-surface));
}
.binding h2 {
  font-size: 1.18rem;
}
.binding h3 {
  font-size: 1rem;
}
.toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.pair,
.records {
  display: grid;
  gap: 12px;
}
.pair {
  grid-template-columns: repeat(2, minmax(0, 1fr));
  margin: 12px 0;
}
.records {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 310px), 1fr));
}
.empty {
  padding: 20px 0;
  opacity: 0.72;
}
.binding small {
  opacity: 0.76;
}
.binding summary {
  cursor: pointer;
}
@media (max-width: 580px) {
  .pair {
    grid-template-columns: 1fr;
  }
  .records {
    grid-template-columns: 1fr;
  }
}
</style>
