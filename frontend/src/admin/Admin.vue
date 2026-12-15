<script setup lang="ts">
import OpenGraphSettings from "./OpenGraphSettings.vue";
import AdminGameMatches from './AdminGameMatches.vue';
import AdminAnnouncements from './AdminAnnouncements.vue';
import MediaCacheStatus from "./MediaCacheStatus.vue";
import LocalDateTime from "../shared/LocalDateTime.vue";
import LoadingOverlay from "../shared/LoadingOverlay.vue";
import ListPagination from "../shared/ListPagination.vue";
import TaskTable, { taskStatusLabels, type TaskRecord } from "./TaskTable.vue";
import { taskKindLabels, taskTypeOptions, tierLabels } from './task-types';
import { ref, computed, watch, onMounted, onUnmounted } from "vue";
import { useLatestRequest } from "../shared/use-latest-request";
import { useRoute } from "vue-router";
import {
  NButton,
  NCheckbox,
  NInput,
  NSelect,
  NSlider,
  NTreeSelect,
  NAlert,
  NInputNumber,
  useMessage,
} from "naive-ui";
import NavigationMenu from '../app/NavigationMenu.vue';
import AdminNavigation, { adminSections } from './AdminNavigation.vue';
import { api, send } from "../api/api";
import type { components } from '../api/schema';
import TaskConflicts from './feeds/TaskConflicts.vue';
import { resolveBatch } from './feeds/resolve-batch';
import { useLibrary } from "../shared/store";
import { usePageTitle } from "../shared/page-title";
import FeedSourceFields from './feeds/FeedSourceFields.vue';
import FeedFormActions from './feeds/FeedFormActions.vue';
import { defaultScope, feedPlatforms, importScopePlatforms } from './feeds/feed-scope';
import { usePublisherSelection, mergeImportUrls } from "../publishers/publisher-selection";
import Monitors from "./feeds/Monitors.vue";
import Publishers from '../publishers/Publishers.vue';
import HashtagField from "./feeds/HashtagField.vue";
import People from "../people/People.vue";
import Review from "../review/Review.vue";
import DuplicateReview from "../review/DuplicateReview.vue";
import DateRangeHint from "../shared/DateRangeHint.vue";
import AdminAccounts from './accounts/AdminAccounts.vue';
const conflicts = ref<InstanceType<typeof TaskConflicts>>();
const store = useLibrary();
const { selected: publishers, accounts: publisherAccounts } = usePublisherSelection();
const importPlatforms = ref([...feedPlatforms]);
const scope = ref({ ...defaultScope });
const importAccounts = computed(() => publisherAccounts.value.filter(account => importPlatforms.value.includes(account.platform)));
const importUrls = computed(() => mergeImportUrls(importAccounts.value, urls.value));
const targetPlatforms = computed(() => importScopePlatforms(importUrls.value));
const effectiveScope = computed(() => {
  const { retweets, quoted, stories, tagged, reposts } = scope.value;
  return {
    ...(targetPlatforms.value.has('x') ? { retweets, quoted } : {}),
    ...(targetPlatforms.value.has('instagram') ? { stories, tagged, reposts } : {}),
  };
});
const invalidImportRange = computed(() => !effectiveScope.value.reposts && !!start.value && !!end.value && Date.parse(start.value) >= Date.parse(end.value));
const route = useRoute(),
  message = useMessage(),
  authenticated = ref(false),
  checking = ref(true),
  password = ref(""),
  error = ref(""),
  busy = ref(false),
  urls = ref(""),
  hashtags = ref<string[]>([]),
  directory = ref<string | null>(null),
  directories = ref<string[]>([]),
  tasks = ref<TaskRecord[]>([]),
  taskPage = ref(1),
  taskTotal = ref(0),
  tasksLoading = ref(false),
  tasksError = ref(""),
  results = ref<components['schemas']['ImportResult'][]>([]),
  start = ref(""),
  end = ref(""),
  settings = ref<any>(null),
  savingSettings = ref(false),
  schedulingRematch = ref(false),
  applyingMatches = ref(false),
  appliedMatches = ref<components['schemas']['AppliedMatches'] | null>(null);
const matchActionBusy = computed(() => savingSettings.value || schedulingRematch.value || applyingMatches.value);
function matchRange(key: 'threshold' | 'margin') {
  const publisherKey = `publisher_${key}`;
  return computed({
    get: () => [Number(settings.value[publisherKey] ?? settings.value[key]), Number(settings.value[key])],
    set: (values: number[]) => {
      settings.value[publisherKey] = Math.min(...values);
      settings.value[key] = Math.max(...values);
    },
  });
}
const matchThresholds = matchRange('threshold');
const matchMargins = matchRange('margin');
const section = computed(() => String(route.params.section || "import"));
const taskKinds = ref<string[]>(route.query.kind ? [String(route.query.kind)] : []);
const taskStatuses = ref<string[]>([]);
const taskTiers = ref<string[]>([]);
const taskTierOptions = Object.entries(tierLabels).map(([value, label]) => ({ value, label }));
const hasImported = ref(false);
const taskStatusOptions = Object.entries(taskStatusLabels).map(([value, label]) => ({ value, label }));
const hasTaskFilters = computed(() => taskKinds.value.length || taskStatuses.value.length || taskTiers.value.length || hasImported.value);
function clearTaskFilters() {
  taskKinds.value = [];
  taskStatuses.value = [];
  taskTiers.value = [];
  hasImported.value = false;
}
watch([taskKinds, taskStatuses, taskTiers, hasImported], () => {
  tasksError.value = "";
  void loadTasks(1);
});
const taskPageSize = 20;
const taskPageCount = computed(() =>
  Math.max(1, Math.ceil(taskTotal.value / taskPageSize)),
);
let taskRequest = 0;
let taskPending = false;
let taskMutation = 0;
const pendingActions = ref(new Set<number>());
const taskRead = useLatestRequest();
let requestedTaskPage = 1;
async function loadTasks(page = taskPage.value, background = false) {
  if (background && taskPending) return;
  const signal = taskRead.start();
  const request = ++taskRequest;
  const mutation = taskMutation;
  requestedTaskPage = page;
  taskPending = true;
  tasksLoading.value = !background;
  const query = new URLSearchParams({ page: String(page), page_size: String(taskPageSize) });
  taskKinds.value.forEach(key => query.append(key in taskKindLabels ? 'kind' : 'subtype', key));
  taskTiers.value.forEach(tier => query.append('tier', tier));
  if (hasImported.value) query.set('has_imported', 'true');
  taskStatuses.value.forEach((status) => query.append("status", status));
  try {
    const data = await api<{
      items: TaskRecord[];
      total: number;
      page: number;
    }>(`/admin/tasks?${query}`, { signal });
    if (request !== taskRequest || (background && mutation !== taskMutation)) return;
    tasks.value = data.items;
    taskTotal.value = data.total;
    taskPage.value = data.page;
    tasksError.value = "";
  } catch (e) {
    if (request === taskRequest) tasksError.value = (e as Error).message;
  } finally {
    if (request === taskRequest) taskPending = tasksLoading.value = false;
  }
}
const sectionTitle = computed(() => adminSections.find(item => item.id === section.value)?.label || '管理工作台');
usePageTitle(() => {
  if (!checking.value && !authenticated.value) return "管理员登录";
  return sectionTitle.value;
});
async function refresh() {
  if (section.value === "import") {
    await Promise.all([
      api("/admin/directories").then(value => directories.value = value),
      loadTasks(),
      store.load(),
    ]);
  } else if (section.value === "settings") {
    settings.value = await api("/admin/settings");
  } else if (!['announcements', 'accounts'].includes(section.value)) {
    if (section.value === 'people') store.invalidateLibrary();
    await store.load();
  }
}
async function login() {
  busy.value = true;
  error.value = "";
  try {
    await send("/login", { password: password.value });
    password.value = "";
    authenticated.value = true;
    await refresh();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function logout() {
  await send("/logout", {});
  authenticated.value = false;
}
function resetImport() {
  if (busy.value) return;
  publishers.value = [];
  importPlatforms.value = [...feedPlatforms];
  scope.value = { ...defaultScope };
  urls.value = "";
  hashtags.value = [];
  directory.value = null;
  start.value = "";
  end.value = "";
  error.value = "";
  results.value = [];
}
async function submitImport() {
  if (busy.value || invalidImportRange.value || (!importUrls.value.length && directory.value === null)) return;
  busy.value = true;
  error.value = "";
  try {
    const options = {
      hashtags: importUrls.value.length ? [...hashtags.value] : [],
      scope: effectiveScope.value,
      ...(effectiveScope.value.reposts ? {} : { start: start.value, end: end.value }),
    };
    results.value = await send("/admin/import", { ...options, urls: importUrls.value, directory: directory.value });
    await resolveBatch(conflicts.value!, results.value, (selected, resolutions) =>
      send("/admin/import", { ...options, urls: selected.map(row => row.value), resolutions }));
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function taskAction(id: number, action: string) {
  if (pendingActions.value.has(id)) return;
  pendingActions.value.add(id);
  try {
    const path = `/admin/tasks/${id}/${action}`;
    let result: components['schemas']['ActionResult'] = await send(path, {});
    let changed = false;
    while (result.conflict) {
      const [resolution] = await conflicts.value!.choose([result.conflict], changed);
      if (!resolution) return;
      result = await send(path, { resolution });
      changed = true;
    }
    if (result.duplicate) {
      message.info(`单帖已有任务 #${result.task_id}，已跳过`);
      return;
    }
    taskMutation++;
    const row = tasks.value.find(task => task.id === id);
    if (row && result.task) Object.assign(row, result.task);
    const retryIds = row?.retry_info?.task_ids;
    message.success(action === 'cancel' ? '取消请求已提交' : retryIds?.length ? `重试已提交：${retryIds.map(id => `#${id}`).join('、')}` : '重试已提交');
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    pendingActions.value.delete(id);
  }
}
async function rematchBelowThreshold() {
  if (matchActionBusy.value) return;
  schedulingRematch.value = true;
  try {
    const { images } = await send('/admin/settings/rematch-below-threshold', {});
    message.success(images ? `已安排重新匹配 ${images} 张图片，可在任务列表查看进度` : '没有需要重新匹配的图片');
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    schedulingRematch.value = false;
  }
}
async function applyAboveThreshold() {
  if (matchActionBusy.value) return;
  applyingMatches.value = true;
  try {
    appliedMatches.value = await send('/admin/settings/apply-above-threshold', {});
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    applyingMatches.value = false;
  }
}
async function saveSettings() {
  if (matchActionBusy.value) return;
  savingSettings.value = true;
  const submittedTitle = settings.value.site_title;
  try {
    await send("/admin/settings", settings.value, "PUT");
    store.siteTitle = submittedTitle.trim();
    if (settings.value.site_title === submittedTitle) settings.value.site_title = store.siteTitle;
    message.success("设置已保存");
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    savingSettings.value = false;
  }
}
watch(section, () => {
  taskRequest++;
  taskRead.cancel();
  taskPending = tasksLoading.value = false;
  if (authenticated.value) void refresh().catch(e => error.value = e.message);
});
function onVisibility() {
  if (document.visibilityState === "visible" && authenticated.value &&
      section.value === "import" && !tasksLoading.value) void loadTasks(taskPage.value, true);
}
document.addEventListener("visibilitychange", onVisibility);
let interval: ReturnType<typeof setInterval>;
onMounted(async () => {
  try {
    await api("/session");
    authenticated.value = true;
    await refresh();
  } catch (e) {
    if (authenticated.value) error.value = (e as Error).message;
  } finally {
    checking.value = false;
  }
  interval = setInterval(async () => {
    if (
      authenticated.value &&
      section.value === "import" &&
      !tasksLoading.value &&
      document.visibilityState === "visible"
    )
      await loadTasks(taskPage.value, true);
  }, 3000);
});
onUnmounted(() => {
  clearInterval(interval);
  document.removeEventListener("visibilitychange", onVisibility);
  taskRequest++;
});
</script>
<template>
  <div v-if="checking" class="initial-loading" aria-busy="true"><LoadingOverlay show center label="正在检查登录状态…" /></div>
  <main v-else-if="!authenticated" class="login">
    <h1>管理员登录</h1>
    <p class="muted">登录后可导入照片、整理人物和审核识别结果</p>
    <n-alert v-if="error" type="error">{{ error }}</n-alert>
    <form @submit.prevent="login">
      <label class="field-label"
        >管理员密码<n-input
          v-model:value="password"
          type="password"
          placeholder="输入管理员密码"
          :input-props="{ autocomplete: 'current-password' }" /></label
      ><n-button class="stable-loading-button" attr-type="submit" type="primary" block :loading="busy"
        >登录工作台</n-button
      >
    </form>
    <router-link to="/">返回照片库</router-link>
  </main>
  <main v-else class="admin-shell" :class="{ 'duplicates-shell': section === 'duplicates' }">
    <NavigationMenu v-slot="{ drawer, close }" :title="sectionTitle" menu="管理菜单" drawer-title="管理工作台">
      <AdminNavigation :section="section" :drawer="drawer" @navigate="close" @logout="close(); logout()" />
    </NavigationMenu>
    <section class="admin-content">
      <h1>{{ sectionTitle }}</h1>
      <Monitors v-if="section === 'monitors'" />
      <AdminAccounts v-else-if="section === 'accounts'" />
      <AdminGameMatches v-else-if="section === 'game-matches'" />
      <AdminAnnouncements v-else-if="section === 'announcements'" />
      <Publishers v-else-if="section === 'publishers'" />
      <n-alert v-if="error" type="error" closable @close="error = ''">{{
        error
      }}</n-alert><template v-if="section === 'import'"
        ><TaskConflicts ref="conflicts" />
        <p class="intro">
          添加帖子或账号链接，或导入已挂载的 gallery-dl 目录
        </p>
        <form class="feed-form import-form" @submit.prevent="submitImport" @reset.prevent="resetImport">
          <FeedSourceFields v-model:publishers="publishers" v-model:platforms="importPlatforms" v-model:scope="scope" :disabled="busy" :target-platforms="targetPlatforms" single-import>
            <p v-if="publishers.length && !importAccounts.length" class="hint" role="status">没有匹配的发布者账号，仍可导入手动链接或目录</p>
            <label class="field-label">链接，每行一个<n-input v-model:value="urls" type="textarea" :autosize="{ minRows: 4, maxRows: 8 }" placeholder="https://www.instagram.com/p/…&#10;https://x.com/username/status/…" /></label>
          </FeedSourceFields>
          <HashtagField v-model="hashtags" :disabled="busy || !importUrls.length" />
          <label class="field-label"
            >或选择导入目录<n-select
              v-model:value="directory"
              clearable
              :options="directories.map((d) => ({ label: d, value: d }))"
              placeholder="挂载目录中的图片与 JSON sidecar"
          /></label>
          <div class="import-dates">
            <div class="inline-form">
              <label class="field-label">开始时间<LocalDateTime aria-label="开始时间" v-model="start" :disabled="busy || effectiveScope.reposts" /></label>
              <label class="field-label">结束时间（不含）<LocalDateTime aria-label="结束时间（不含）" v-model="end" :disabled="busy || effectiveScope.reposts" /></label>
            </div>
            <p v-if="effectiveScope.reposts" class="hint" role="status">包含 Instagram 转发时，不能按日期筛选</p>
            <DateRangeHint v-else :start="start" :end="end" />
            <n-alert v-if="invalidImportRange" type="error">结束时间必须晚于开始时间</n-alert>
          </div>
          <FeedFormActions :busy="busy" :disabled="invalidImportRange || (!importUrls.length && directory === null)">创建导入任务</FeedFormActions>
          <p class="hint">
            再次导入同一账号可获取新增照片，已收录和回收站中的媒体会在下载前跳过
          </p>
        </form>
        <div v-for="(r, i) in results" :key="i" class="import-result">
          <span>{{ r.value }}</span><strong>{{
            r.status === "invalid"
              ? "无效链接"
              : r.status === "duplicate"
                ? "重复链接 / 已在队列"
                : r.status === "conflict" ? "已放弃新任务" : "已加入队列"
          }}</strong>
        </div>
        <div class="task-heading"><h2>任务记录</h2><span>{{ taskTotal }} 条</span>
          <button v-if="hasTaskFilters" type="button" class="text-button" @click="clearTaskFilters">清空筛选</button>
        </div>
        <div class="task-filters">
          <label class="field-label">任务类型
            <n-tree-select v-model:value="taskKinds" role="group" aria-label="任务类型" multiple checkable cascade
              filterable clearable check-strategy="parent" :max-tag-count="1" :options="taskTypeOptions" placeholder="全部类型" />
          </label>
          <label class="field-label">任务状态
            <n-select v-model:value="taskStatuses" role="group" aria-label="任务状态" multiple clearable filterable :max-tag-count="1"
              :input-props="{ 'aria-label': '任务状态' }" placeholder="全部状态" :options="taskStatusOptions" />
          </label>
          <label class="field-label">调度档
            <n-select v-model:value="taskTiers" role="group" aria-label="调度档" multiple clearable filterable :max-tag-count="1"
              :input-props="{ 'aria-label': '调度档' }" placeholder="全部档位" :options="taskTierOptions" />
          </label>
          <n-checkbox v-model:checked="hasImported">有新入库</n-checkbox>
        </div>
        <div class="loading-region" :aria-busy="tasksLoading">
        <LoadingOverlay :show="tasksLoading" label="正在加载任务记录…" />
        <n-alert v-if="tasksError" type="error" title="任务记录加载失败">
          {{ tasksError }}
          <n-button class="stable-loading-button"
            :loading="tasksLoading"
            @click="loadTasks(requestedTaskPage)"
            >重新加载</n-button
          >
        </n-alert>

        <div
          v-if="!tasks.length && !tasksError"
          :style="{ visibility: tasksLoading ? 'hidden' : undefined }"
          class="empty-state"
        >
          <template v-if="hasTaskFilters">
            <h3>没有符合筛选条件的任务</h3>
            <n-button @click="clearTaskFilters">清空筛选</n-button>
          </template>
          <template v-else>
            <h3>还没有导入任务</h3>
            <p>创建任务后，可在这里查看进度、取消或重试</p>
          </template>
        </div>
        <TaskTable v-if="tasks.length" :tasks="tasks" :loading="tasksLoading" :pending-actions="pendingActions" @action="taskAction" />
        <nav
          v-if="taskTotal > 0"
          class="flex items-center gap-3 flex-wrap justify-between mt-5 tabular-nums"
          aria-label="任务记录分页"
        >
          <span class="muted">共 {{ taskTotal }} 条 · 每页 {{ taskPageSize }} 条</span>
          <ListPagination :page="taskPage" :page-count="taskPageCount" :disabled="tasksLoading" @change="loadTasks" />
        </nav></div></template
      ><People v-else-if="section === 'people'" /><Review
        v-else-if="section === 'review'"
      /><DuplicateReview v-else-if="section === 'duplicates'"
      /><template v-else-if="section === 'settings' && settings"
        ><form class="settings-form" @submit.prevent="saveSettings">
          <h2>站点信息</h2>
          <label class="field-label"
            >站点标题<n-input
              v-model:value="settings.site_title"
              :input-props="{ 'aria-label': '站点标题' }"
              placeholder="输入站点标题"
              maxlength="100"
              show-count
              :disabled="savingSettings"
          /></label>
          <p class="hint">显示在页面顶部和浏览器标签页，最多 100 个字符</p>
          <h2>图片审核包</h2>
          <label class="field-label">Agent 审核规则<n-input
            v-model:value="settings.agent_review_rules" type="textarea"
            :input-props="{ 'aria-label': 'Agent 审核规则', 'aria-describedby': 'review-rules-help' }"
            :autosize="{ minRows: 3, maxRows: 12 }" maxlength="4000" show-count :disabled="savingSettings"
          /></label>
          <p id="review-rules-help" class="hint">保存后随新导出的审核包发送。未明确指定回收标准时，agent 不应建议回收图片。</p>
          <h2>链接分享（Open Graph）</h2>
          <p class="hint">分别设置两个前端的分享卡片。标题留空时使用站点标题，其余留空则不提供对应信息。</p>
          <OpenGraphSettings v-model="settings" label="中文前端" suffix="" :disabled="savingSettings" />
          <OpenGraphSettings v-model="settings" label="日语只读前端" suffix="_ja" :disabled="savingSettings" />
          <p class="hint">URL 须以 https:// 或 http:// 开头。预览图须可公开访问；站点 URL 填写对应前端的公开地址。保存后生效，分享平台已有的缓存可能延迟更新。</p>
          <h2>人脸检测</h2>
          <label class="field-label"
            >人脸检测阈值<n-input-number
              :value="settings.detection_threshold == null ? null : Number(settings.detection_threshold)"
              @update:value="settings.detection_threshold = $event"
              :input-props="{ 'aria-label': '人脸检测阈值', 'aria-describedby': 'detection-threshold-help' }"
              :min="0"
              :max="1"
              :step="0.01"
              :disabled="savingSettings"
          /></label>
          <p id="detection-threshold-help" class="hint">
            范围 0–1，默认 0.5。调低可检出更多人脸，也可能增加误检；调高可减少误检，也可能漏检。
            保存后用于后续检测和参考图上传；已有照片需重新检测才会应用
          </p>
          <h2>人物匹配</h2>
          <p class="muted">
            匹配度不表示准确率。只有同时满足阈值和领先差值时才会自动采用
          </p>
          <div role="group" aria-label="最低匹配度" class="field-label">
            <span>最低匹配度 · 发布者 {{ matchThresholds[0].toFixed(2) }} / 普通 {{ matchThresholds[1].toFixed(2) }}</span>
            <n-slider v-model:value="matchThresholds" range :min="0" :max="1" :step="0.01" :disabled="savingSettings" />
          </div>
          <div role="group" aria-label="领先第二人选的差值" class="field-label">
            <span>领先第二人选的差值 · 发布者 {{ matchMargins[0].toFixed(2) }} / 普通 {{ matchMargins[1].toFixed(2) }}</span>
            <n-slider v-model:value="matchMargins" range :min="0" :max="1" :step="0.01" :disabled="savingSettings" />
          </div>
          <p class="hint">只自动匹配第一名。第一名是任一来源帖的发布者或共同作者时，使用发布者的最低匹配度和领先差值。来源包括同组重复版本</p>
          <div class="match-actions">
            <n-button attr-type="button" :loading="applyingMatches" :disabled="matchActionBusy"
              @click="applyAboveThreshold">应用达标的候选结果</n-button>
            <n-button attr-type="button" :loading="schedulingRematch" :disabled="matchActionBusy"
              @click="rematchBelowThreshold">重新匹配低于阈值的图片</n-button>
          </div>
          <p class="hint">两项操作均使用已保存的设置。应用直接采用已有候选，每次最多 200 张图片；重新匹配则用最新参考库复查低于阈值的自动认定</p>
          <div v-if="appliedMatches">
            <p role="status">本次已应用 {{ appliedMatches.faces }} 张人脸，涉及 {{ appliedMatches.image_ids.length }} 张图片<span v-if="appliedMatches.has_more">。仍有达标图片，再次点击可继续应用</span></p>
            <div v-if="appliedMatches.image_ids.length" class="match-links" aria-label="本批图片审核链接">
              <router-link v-for="id in appliedMatches.image_ids" :key="id" :to="{ path: '/admin/review', query: { state: 'image', image: id } }">#{{ id }}</router-link>
            </div>
          </div>
          <h2>认脸挑战</h2>
          <label class="field-label">出题最低匹配度<n-input-number
            :value="settings.face_game_threshold === null ? null : Number(settings.face_game_threshold ?? 0.3)"
            @update:value="settings.face_game_threshold = $event"
            :input-props="{ 'aria-label': '出题最低匹配度', 'aria-describedby': 'face-game-threshold-help' }"
            :min="0" :max="1" :step="0.01" :disabled="savingSettings"
          /></label>
          <p id="face-game-threshold-help" class="hint">默认 0.3。只有自动检测到、且当前标注人物的匹配度达到此值的人脸才可用于出题。</p>
          <h2>视觉去重</h2>
          <label class="field-label"
            >pHash 最大距离<n-input-number
              :value="Number(settings.phash_distance)"
              @update:value="settings.phash_distance = $event"
              :min="0"
              :max="64" /></label
          ><label class="field-label"
            >长宽比最大差异<n-input-number
              :value="Number(settings.aspect_tolerance)"
              @update:value="settings.aspect_tolerance = $event"
              :min="0"
              :max="1"
              :step="0.01" /></label
          >
          <label class="field-label">自动合并 SSIM 下限<n-input-number
            :value="settings.ssim_threshold == null ? null : Number(settings.ssim_threshold)"
            @update:value="settings.ssim_threshold = $event" :input-props="{ 'aria-label': '自动合并 SSIM 下限' }"
            :min="0" :max="1" :step="0.01" :disabled="savingSettings" /></label>
          <p class="hint">自动合并还须通过 pHash、长宽比和跨组检查。修改阈值不会撤销已有合并或人工决定。</p>
          <n-button class="stable-loading-button"
            type="primary"
            attr-type="submit"
            :loading="savingSettings"
            :disabled="matchActionBusy || !settings.site_title?.trim() || settings.detection_threshold == null || settings.face_game_threshold === null || settings.ssim_threshold == null"
            >保存设置</n-button
          >
        </form>
        <MediaCacheStatus />
        <h2>识别模型</h2>
        <p>
          {{
            settings.models_ready
              ? "模型文件已安装"
              : "模型尚未安装，请按部署文档安装后再处理图片"
          }}
        </p></template
      >
    </section>
  </main>
</template>

<style scoped>
.login {
  max-width: 440px;
  margin: 10vh auto;
  padding: 28px;
}
.login > p {
  margin: 12px 0 24px;
}
.login > a {
  @apply block mt-6;
}
.admin-shell {
  display: grid;
  grid-template-columns: 192px minmax(0, 1fr);
  flex: 1;
  min-height: 0;
}
.admin-content {
  @apply px-4 py-6 sm:px-6 lg:px-9 lg:py-7;
  max-width: 1400px;
  min-width: 0;
  width: 100%;
}
.admin-content > h1 {
  margin-bottom: 24px;
}
.intro {
  @apply text-muted mb-6;
}
.import-form {
  margin-bottom: 32px;
}
.import-result {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  padding: 10px 0;
  border-bottom: 1px solid var(--line);
  overflow-wrap: anywhere;
}
.admin-content > :deep(h2) {
  @apply mt-8 mb-4;
}
.settings-form {
  max-width: 560px;
}
.settings-form :deep(h2) {
  margin: 32px 0 12px;
}
.settings-form :deep(.n-input-number) {
  max-width: 240px;
}
.duplicates-shell {
  @apply flex-1 min-h-0;
}
.duplicates-shell .admin-content {
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 16px 24px;
  gap: 12px;
}
.duplicates-shell .admin-content > h1 { margin: 0; }
@media (width >= theme('breakpoint.md')) and (height <= theme('verticalBreakpoint.compact')) {
  .admin-shell { grid-template: auto minmax(0, 1fr) / minmax(0, 1fr); }
}
@screen lt-md {
  .admin-shell { grid-template-columns: minmax(0, 1fr); }
}
@media (width < theme('breakpoint.md')), (height <= theme('verticalBreakpoint.compact')) {
  .duplicates-shell .admin-content { padding: 8px 16px; gap: 8px; }
  .duplicates-shell .admin-content > h1 { display: none; }
}
.initial-loading { @apply relative flex-1 min-h-0; }
.match-actions, .match-links { @apply flex items-center flex-wrap gap-y-2 gap-x-3; }
.match-actions { margin-top: 12px; }
.match-links { max-height: 15rem; overflow-y: auto; }
.import-dates { @apply grid gap-2 my-4; }
.import-dates :is(.inline-form, .field-label, .hint) { margin: 0; }
.task-filters {
  @apply grid grid-cols-2 items-end gap-2 mb-3 sm:gap-3 sm:mb-0;
}
@screen sm { .task-filters { grid-template-columns: minmax(0, 1.4fr) repeat(2, minmax(0, 1fr)) auto; } }
.task-heading { display: flex; align-items: center; flex-wrap: wrap; min-height: 44px; gap: 8px; margin: 24px 0 12px; }
.task-heading h2 { margin: 0; }
.task-heading > span { @apply text-muted tabular-nums; }
.task-heading > button { margin-inline-start: auto; }
.task-filters > .n-checkbox { @apply min-h-11 items-center justify-self-start; }
.task-filters :deep(.n-base-selection-tags) { flex-wrap: nowrap; }
.task-filters :deep(.n-base-selection) { min-height: 44px; }
.task-filters :deep(.n-tree-select .n-base-selection) { --n-height: 44px !important; }
.task-filters :deep(.n-base-selection-tag-wrapper:first-child), .task-filters :deep(.n-tag__content) { @apply min-w-0 overflow-hidden text-ellipsis; }
.task-filters .field-label {
  @apply flex-1 min-w-0 m-0;
}
</style>
