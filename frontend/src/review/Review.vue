<script setup lang="ts">
import LocalDateTime from "../shared/LocalDateTime.vue";
import { ArchiveRestore, ArrowUpRight, EyeOff, Plus, Save, Trash2, X } from '@lucide/vue';
import LoadingOverlay from "../shared/LoadingOverlay.vue";
import ListPagination from "../shared/ListPagination.vue";
import Filters from "../filters/Filters.vue";
import { emptyFilter, fromQuery, toQuery, hasFilters } from "../filters/filters";
import TrashReview from "./TrashReview.vue";
import ReviewPackages from "./ReviewPackages.vue";
import ReviewPackageExport from "./ReviewPackageExport.vue";
import { useReviewShortcuts } from "./review-shortcuts";
import { useConfirm } from "../shared/confirm";
const confirm = useConfirm();
import { ref, onMounted, onUnmounted, computed, watch, nextTick } from "vue";
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from "vue-router";
import {
  NButton,
  NDropdown,
  NSelect,
  NCheckbox,
  NRadio,
  NRadioGroup,
  NAlert,
  NInput,
  NModal,
  useMessage,
  type DropdownOption,
} from "naive-ui";
import { api, send, platformLabel, dateLabel } from "../api/api";
import { useLibrary } from "../shared/store";
import { useLatestRequest } from "../shared/use-latest-request";
import { useStripThumbnails } from "./use-strip-thumbnails";
import FeedbackPanel from "../gallery/FeedbackPanel.vue";
import DetailDialogs from "../gallery/DetailDialogs.vue";
import { detailEntryState } from "../gallery/detail-navigation";
import FaceBoxEditor from "./FaceBoxEditor.vue";
import PersonDetailsFields from "../people/PersonDetailsFields.vue";
import { emptyGroup, personGroupPayload, type SelectedGroup } from "../people/person-groups";
import PersonSelect from "../people/PersonSelect.vue";
import MatchScore from "../recognition/MatchScore.vue";
const route = useRoute();
const router = useRouter();
const suggestionsView = computed(() => route.query.view === 'suggestions');
const detailOpen = computed(() => Boolean(route.query.post || route.query.photo));
const targetImage = computed(() => {
  const id = typeof route.query.image === "string" ? Number(route.query.image) : NaN;
  return Number.isSafeInteger(id) && id > 0 ? id : null;
});
const reviewStates = ["image", "review", "feedback", "unknown", "repeated_person", "game_ineligible", "no_faces", "failed", "incomplete", "pending", "trash", "all"];
const state = computed({
  get: () => {
    const value = route.query.state === "hidden" ? "trash" : route.query.state;
    if (typeof value === "string" && reviewStates.includes(value)) return value;
    return "review";
  },
  set: (value: string) => {
    void router.replace({ query: { ...route.query, state: value, page: undefined, image: undefined } });
  },
});
const filter = computed(() => ({ ...fromQuery(route.query), include_no_faces: false, sort: "newest" as const }));
const filterQuery = computed(() => toQuery(filter.value));
const sortOptions = [
  { value: 'default', label: '默认顺序' },
  { value: 'newest', label: '发布时间：最新优先' },
  { value: 'oldest', label: '发布时间：最早优先' },
  { value: 'confidence', label: '识别置信度：最低优先' },
  { value: 'unknown_faces', label: '未知人脸：从多到少' },
];
const sort = computed(() => sortOptions.find(option => option.value === route.query.sort)?.value ?? 'default');
async function changeSort(value: string) {
  if ((dirty.value || Object.keys(facePeople.value).length) && !await confirm('有未保存的修改，确定更改排序并放弃吗？')) return;
  stopDrawing();
  boxPerson.value = null;
  sourceEdit.value = null;
  newPersonFace.value = null;
  facePeople.value = {};
  await router.replace({ query: { ...route.query, sort: value === 'default' ? undefined : value, page: undefined, image: undefined } });
}
const page = computed(() => {
  const value = typeof route.query.page === "string" ? Number(route.query.page) : 1;
  return Number.isSafeInteger(value) && value > 0 ? value : 1;
});
const pageCount = ref(1);
const total = ref(0);
const pageKey = (number: number) => JSON.stringify([state.value, filterQuery.value, sort.value, number]);
const queryKey = computed(() => pageKey(page.value));
const showFilters = ref(false);
const draftFilter = ref(emptyFilter());
function openFilters() {
  draftFilter.value = { ...filter.value, people: [...filter.value.people], publishers: [...filter.value.publishers] };
  showFilters.value = true;
}
async function applyFilters() {
  if (dirty.value && !await confirm("有未保存的修改，确定放弃吗？")) return;
  stopDrawing();
  sourceEdit.value = null;
  newPersonFace.value = null;
  const query = { ...route.query };
  for (const key of ["people", "match", "publishers", "start", "end"]) delete query[key];
  await router.replace({ query: { ...query, ...toQuery(draftFilter.value), page: undefined,
    image: state.value === "image" ? route.query.image : undefined,
  } });
  showFilters.value = false;
}
const store = useLibrary(),
  message = useMessage(),
  images = ref<any[]>([]),
  selected = ref<number[]>([]),
  error = ref(""),
  loading = ref(false),
  deleting = ref(false),
  acting = ref(false),
  current = ref(0),
  drawing = ref(false),
  boxPerson = ref<number | null>(null),
  facePeople = ref<Record<number, number | null>>({}),
  box = ref(""),
  savingBox = ref(false),
  savingFaces = ref(false),
  sourceEdit = ref<any>(null);
const newPersonFace = ref<any>(null),
  newPersonName = ref(""),
  newPersonNameJa = ref(""),
  newPersonGroups = ref<SelectedGroup[]>([]),
  newPersonAccounts = ref<{ platform: string; username: string }[]>([]),
  newGroup = ref(emptyGroup()),
  addReference = ref(true),
  creatingPerson = ref(false),
  createError = ref("");
const moreFace = ref<number | null>(null);
const feedbackRefreshVersion = ref(0);
const personDirty = computed(
  () =>
    !!(
      newPersonName.value ||
      newPersonNameJa.value ||
      newPersonGroups.value.length ||
      newPersonAccounts.value.length ||
      newGroup.value.name || newGroup.value.name_ja
    ),
);
const dirty = computed(
  () =>
    !!box.value ||
    !!sourceEdit.value ||
    !!(newPersonFace.value && personDirty.value),
);
function openNewPerson(face: any) {
  newPersonFace.value = { ...face };
  newPersonName.value = "";
  newPersonNameJa.value = "";
  newPersonGroups.value = [];
  newPersonAccounts.value = [];
  newGroup.value = emptyGroup();
  addReference.value = !!face.has_embedding;
  createError.value = "";
}
async function closeNewPerson() {
  if (creatingPerson.value) return;
  if (!personDirty.value || await confirm("有未保存的修改，确定放弃吗？"))
    newPersonFace.value = null;
}
async function createPerson() {
  if (
    creatingPerson.value ||
    !newPersonName.value.trim() ||
    !newPersonFace.value
  )
    return;
  creatingPerson.value = true;
  createError.value = "";
  try {
    const created = await send(
      `/admin/faces/${newPersonFace.value.id}/person`,
      {
        name: newPersonName.value.trim(),
        name_ja: newPersonNameJa.value,
        ...personGroupPayload(newPersonGroups.value, newGroup.value),
        accounts: newPersonAccounts.value.map((a) => ({
          ...a,
          username: a.username.trim(),
        })),
        revision: newPersonFace.value.revision,
        add_reference: addReference.value,
      },
    );
    const face = newPersonFace.value;
    Object.assign(face, { person_id: created.id, locked: true, revision: face.revision + 1 });
    delete facePeople.value[face.id];
    newPersonFace.value = null;
    message.success("人物已创建，当前人脸已确认");
    store.applyPerson(created);
    await reconcileFaces();
  } catch (e) {
    if (newPersonFace.value) createError.value = (e as Error).message;
    else message.error(`人物已创建，但列表刷新失败：${(e as Error).message}`);
  } finally {
    creatingPerson.value = false;
  }
}
function confirmLeavingReview() {
  if (savingBox.value || savingFaces.value || acting.value || deleting.value) return false;
  return !(dirty.value || Object.keys(facePeople.value).length) || confirm("有未保存的修改，确定离开吗？");
}
onBeforeRouteLeave(confirmLeavingReview);
onBeforeRouteUpdate((to, from) => (to.path === from.path && to.query.view === from.query.view) || confirmLeavingReview());
function unload(e: BeforeUnloadEvent) {
  if (dirty.value) {
    e.preventDefault();
    e.returnValue = "";
  }
}
const boxesHidden = ref(false);
function hideBoxes(event: PointerEvent) {
  if (!event.isPrimary || event.button !== 0) return;
  (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  boxesHidden.value = true;
}
function showBoxes() {
  boxesHidden.value = false;
}
onMounted(() => {
  window.addEventListener("beforeunload", unload);
  window.addEventListener("blur", showBoxes);
});
onUnmounted(() => {
  window.removeEventListener("beforeunload", unload);
  window.removeEventListener("blur", showBoxes);
});
const active = computed(() => images.value[current.value]);
const thumbnailStrip = ref<HTMLElement>();
useStripThumbnails(thumbnailStrip, () => images.value.map(image => image.id));
const actionIds = computed(() =>
  selected.value.length ? selected.value : active.value ? [active.value.id] : [],
);
const actionsDisabled = computed(() =>
  !actionIds.value.length || !!error.value || loading.value || deleting.value || acting.value || savingBox.value || savingFaces.value,
);
const navigationDisabled = computed(() =>
  loading.value || deleting.value || acting.value || savingBox.value || savingFaces.value,
);
function moveImage(index: number) {
  if (navigationDisabled.value || index < 0 || index >= images.value.length) return;
  current.value = index;
}
async function changePage(number: number) {
  if (navigationDisabled.value || number < 1 || number > pageCount.value) return;
  if ((dirty.value || Object.keys(facePeople.value).length) && !await confirm("有未保存的修改，确定翻页并放弃吗？")) return;
  await router.replace({ query: { ...route.query, page: number > 1 ? String(number) : undefined, image: undefined } });
}
useReviewShortcuts({
  escape: { run: stopDrawing, enabled: () => drawing.value },
  arrowleft: { run: () => moveImage(current.value - 1), enabled: () => current.value > 0 },
  arrowright: { run: () => moveImage(current.value + 1), enabled: () => current.value < images.value.length - 1 },
  c: { run: () => batchEdit(), enabled: () => !showDeleted.value && !actionsDisabled.value && pendingFaces.value.length > 0 },
  d: { run: () => deleteImages(actionIds.value), enabled: () => !selectedFaces.value.length && !showDeleted.value && state.value !== "trash" && !actionsDisabled.value },
}, () => !suggestionsView.value && !detailOpen.value && state.value !== "trash" && !!active.value && !navigationDisabled.value && !sourceEdit.value && !newPersonFace.value && moreFace.value === null);
const visibleFaces = computed<any[]>(() =>
  active.value?.faces.filter((face: any) => !face.ignored) ?? [],
);
const deletedFaces = computed<any[]>(() => [
  ...(active.value?.deleted_faces ?? []), ...(active.value?.faces.filter((face: any) => face.ignored) ?? []),
]);
const showDeleted = ref(false);
watch(() => deletedFaces.value.length, count => { if (!count) showDeleted.value = false; });
const selectedFaceIds = ref<number[]>([]);
const selectedFaces = computed(() => visibleFaces.value.filter(face => selectedFaceIds.value.includes(face.id)));
const editorImage = computed(() => ({ ...active.value, faces: showDeleted.value ? deletedFaces.value : visibleFaces.value }));
const hoveredFaceId = ref<number | null>(null);
const reviewPreview = ref<HTMLElement>();
watch(() => editorImage.value.faces, () => { hoveredFaceId.value = null; });
function toggleFace(faceId: number, checked: boolean) {
  selectedFaceIds.value = checked ? [...selectedFaceIds.value, faceId] : selectedFaceIds.value.filter(id => id !== faceId);
}
async function activateFace(faceId: number) {
  if (!showDeleted.value) toggleFace(faceId, !selectedFaceIds.value.includes(faceId));
  // Batch actions can wrap after the selection changes.
  await nextTick();
  const row = document.getElementById(`review-face-${faceId}`);
  const preview = reviewPreview.value;
  if (!row || !preview) return;
  const style = getComputedStyle(preview);
  if (style.position === "sticky") {
    // Keep the preview pinned even when the target is near the end of the grid.
    const gridBottom = preview.parentElement!.getBoundingClientRect().bottom;
    const lastTop = gridBottom - preview.getBoundingClientRect().height;
    window.scrollBy(0, Math.min(row.getBoundingClientRect().top, lastTop) - parseFloat(style.top));
  } else {
    row.scrollIntoView({ block: "center" });
  }
  row.focus({ preventScroll: true });
  row.animate({ backgroundColor: ["var(--selection)", "var(--selection)", "transparent"] }, 500);
}
function toggleDeleted() {
  selectedFaceIds.value = [];
  showDeleted.value = !showDeleted.value;
}
const reviewIssues = computed(() => {
  const image = active.value;
  if (!image) return [];
  const issues: string[] = [];
  if (image.detection === "pending") issues.push("等待检测");
  if (image.detection === "failed") issues.push("检测失败");
  if (image.incomplete_image_ids?.length)
    issues.push(`来源待补全（图片 ${image.incomplete_image_ids.map((id: number) => "#" + id).join("、")}）`);
  else if (
    image.incomplete_image_ids === undefined && !image.sources.some(
      (source: any) =>
        source.author != null &&
        source.published_at != null &&
        source.url != null,
    )
  )
    issues.push("来源待补全（缺少完整的发布者、发布时间或链接）");
  if (image.detection === "done" && !image.faces.length)
    issues.push("未检测到人脸，需确认是否漏检");
  const unresolved = image.faces.filter(
    (face: any) => !face.locked && !face.ignored,
  );
  const unknown = unresolved.filter((face: any) => face.person_id == null).length;
  const automatic = unresolved.length - unknown;
  if (unknown) issues.push(`未知人物（${unknown} 个人脸）`);
  if (automatic) issues.push(`自动识别结果待确认（${automatic} 个人脸）`);
  if (image.pending_feedback_count) issues.push(`用户反馈（${image.pending_feedback_count} 条待处理）`);
  return issues;
});
watch(
  () => active.value?.id,
  () => {
    stopDrawing();
    boxPerson.value = null;
    facePeople.value = {};
    moreFace.value = null;
    selectedFaceIds.value = [];
    showDeleted.value = false;
  },
);
let loadVersion = 0;
const imageRequest = useLatestRequest();
let loadedQuery: string | null = null;
function syncQuery(actualPage = page.value) {
  if (suggestionsView.value || state.value === "trash" || loading.value || error.value || loadedQuery !== queryKey.value) return;
  const image = active.value ? String(active.value.id) : undefined;
  const pageParam = actualPage > 1 ? String(actualPage) : undefined;
  if (route.query.state === state.value && route.query.image === image && route.query.page === pageParam) return;
  loadedQuery = pageKey(actualPage);
  void router.replace({ query: { ...route.query, state: state.value, image, page: pageParam } });
}
watch(() => active.value?.id, () => syncQuery());
async function load() {
  await loadImages(false);
}
async function loadCurrent() {
  await loadImages(true);
}
async function reconcileFaces() {
  if (filter.value.people.length || ['game_ineligible', 'repeated_person'].includes(state.value)) return loadCurrent();
  const image = active.value;
  if (!image) return;
  const remains = state.value === 'review' ? reviewIssues.value.length > 0
    : state.value === 'unknown' ? visibleFaces.value.some(face => !face.locked && face.person_id == null)
    : state.value === 'no_faces' ? !visibleFaces.value.length : true;
  if (remains) return;
  images.value.splice(current.value, 1);
  total.value = Math.max(0, total.value - 1);
  current.value = Math.min(current.value, Math.max(0, images.value.length - 1));
  selected.value = selected.value.filter(id => id !== image.id);
  if (!images.value.length) await loadImages(false, 1);
}
async function loadImages(currentOnly: boolean, requestedPage = page.value) {
  if (suggestionsView.value) return;
  let refreshedImage = currentOnly ? active.value : null;
  const signal = imageRequest.start();
  const version = ++loadVersion;
  const requestedState = state.value;
  const requestedKey = queryKey.value;
  let actualPage = requestedPage;
  const filters = new URLSearchParams(filterQuery.value);
  if (sort.value !== 'default') filters.set('sort', sort.value);
  const filtersQuery = filters.size ? `&${filters}` : "";
  const requestedImage = targetImage.value;
  const previousGroup = loadedQuery === requestedKey && requestedImage === active.value?.id
    ? active.value?.group_id : null;
  selected.value = [];
  loading.value = true;
  error.value = "";
  try {
    if (requestedState === "trash") {
      images.value = [];
      loadedQuery = requestedKey;
      return;
    }
    const listPath = `/admin/images?state=${requestedState === "image" ? "all" : requestedState}${filtersQuery}`;
    let result: any[] = [];
    if (requestedState === "image" || refreshedImage) {
      const id = refreshedImage?.id ?? requestedImage;
      if (id) result = await api(`${listPath}&image_id=${id}`, { signal });
      if (version !== loadVersion) return;
      if (requestedState === "image") {
        actualPage = 1;
        pageCount.value = 1;
      } else if (!result.length && images.value.length === 1) {
        refreshedImage = null;
        actualPage = 1;
      } else if (!result.length) total.value--;
    }
    if (requestedState !== "image" && !refreshedImage) {
      const response = await api(`${listPath}&page=${actualPage}`, { signal });
      if (version !== loadVersion) return;
      result = Array.isArray(response) ? response : response.items;
      total.value = response.total ?? result.length;
      pageCount.value = Array.isArray(response) ? 1 : Math.max(1, Math.ceil(response.total / response.page_size));
      actualPage = response.page ?? 1;
    }
    if (refreshedImage) {
      const index = images.value.indexOf(refreshedImage);
      const { id, group_id } = refreshedImage;
      const replacement = result.find((image: any) => group_id != null
        ? image.group_id === group_id : image.id === id);
      if (index >= 0) images.value.splice(index, 1, ...(replacement ? [replacement] : []));
    } else images.value = result;
    selected.value = [];
    const groupIndex = previousGroup == null ? -1 : images.value.findIndex(image => image.group_id === previousGroup);
    const index = groupIndex >= 0 ? groupIndex : images.value.findIndex(image =>
      image.id === requestedImage || image.member_ids?.includes(requestedImage));
    current.value = index >= 0 ? index : Math.min(
      loadedQuery === requestedKey ? current.value : 0,
      Math.max(0, images.value.length - 1),
    );
    loadedQuery = requestedKey;
  } catch (e) {
    if (version === loadVersion) error.value = (e as Error).message;
  } finally {
    if (version === loadVersion) {
      loading.value = false;
      syncQuery(actualPage);
    }
  }
}
watch([queryKey, targetImage, suggestionsView], () => {
  if (suggestionsView.value) {
    imageRequest.cancel();
    loadVersion++;
    loadedQuery = null;
    images.value = [];
    selected.value = [];
    sourceEdit.value = null;
    newPersonFace.value = null;
    loading.value = false;
    return;
  }
  if (loadedQuery !== queryKey.value || loading.value || error.value ||
      (state.value === "image" && targetImage.value !== (active.value?.id ?? null))) {
    void load();
  } else {
    const index = images.value.findIndex(image =>
      image.id === targetImage.value || image.member_ids?.includes(targetImage.value));
    current.value = index >= 0 ? index : 0;
    syncQuery();
  }
});
onUnmounted(() => { loadVersion++; });
function revealCandidate(event: FocusEvent) {
  const target = event.target as HTMLElement;
  target.closest(".n-radio")?.scrollIntoView({ block: "nearest", inline: "nearest" });
}
function facePerson(face: any): number | null {
  const selection = facePeople.value[face.id];
  return selection === undefined ? face.person_id ?? null : selection;
}
function faceMoreOptions(face: any): DropdownOption[] {
  return [
    { label: "人物", key: "person", props: { role: "menuitem" } },
    {
      label: "参考图",
      key: "reference",
      disabled: facePerson(face) === null || !face.has_embedding,
      props: {
        role: "menuitem",
        "aria-disabled": facePerson(face) === null || !face.has_embedding,
        title: facePerson(face) === null
          ? "请先选择人物"
          : !face.has_embedding ? "此人脸暂无有效特征" : undefined,
      },
    },
  ];
}
async function selectFaceMore(key: string | number, face: any) {
  moreFace.value = null;
  if (savingFaces.value) return;
  if (key === "person") {
    openNewPerson(face);
    return;
  }
  const personId = facePerson(face);
  if (key !== "reference" || personId === null || !face.has_embedding) return;
  savingFaces.value = true;
  try {
    store.applyPerson(await send(`/admin/people/${personId}/references`, { face_id: face.id }));
    message.success("参考图已添加");
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    savingFaces.value = false;
  }
}
function faceConfirmed(face: any): boolean {
  const personId = facePerson(face);
  return personId === (face.person_id ?? null) && (!!face.locked || personId === null);
}
const pendingFaces = computed(() =>
  (selectedFaces.value.length ? selectedFaces.value : visibleFaces.value).filter(face => !faceConfirmed(face)),
);
async function saveFace(face: any, remove = false) {
  const personId = remove ? null : facePerson(face);
  await send(
    `/admin/faces/${face.id}`,
    {
      revision: face.revision,
      person_id: personId,
      ignored: remove,
      locked: remove || personId !== null,
    },
    "PUT",
  );
  Object.assign(face, { person_id: personId, ignored: remove, locked: remove || personId !== null, revision: face.revision + 1 });
  delete facePeople.value[face.id];
}
async function edit(face: any, remove = false) {
  if (savingFaces.value || (!remove && faceConfirmed(face))) return;
  savingFaces.value = true;
  try {
    await saveFace(face, remove);
    message.success(remove ? "人脸已删除" : "判断已保存");
    await reconcileFaces();
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    savingFaces.value = false;
  }
}
async function batchEdit(remove = false) {
  const faces = remove ? selectedFaces.value : pendingFaces.value;
  if (actionsDisabled.value || showDeleted.value || !faces.length) return;
  savingFaces.value = true;
  try {
    if (remove && !await confirm(`删除所选的 ${faces.length} 个人脸框？删除后可在「已删除」中恢复`)) return;
    const verb = remove ? '已删除' : '已确认';
    const result = await send("/admin/faces", {
      faces: faces.map(face => ({
        id: face.id,
        revision: face.revision,
        person_id: remove ? null : facePerson(face),
        ignored: remove,
        locked: remove || facePerson(face) !== null,
      })),
    }, "PUT");
    for (const face of faces) {
      if (result.saved.includes(face.id)) {
        const personId = remove ? null : facePerson(face);
        Object.assign(face, { person_id: personId, ignored: remove, locked: remove || personId !== null, revision: face.revision + 1 });
        delete facePeople.value[face.id];
      }
    }
    const failures = result.failures.map((failure: { id: number; detail: string }) =>
      `人脸 #${failure.id}：${failure.detail}`);
    selectedFaceIds.value = result.failures.map((failure: {id: number}) => failure.id);
    if (failures.length)
      message.error(`${verb} ${result.saved.length} 个人脸，${failures.length} 个失败。${failures.join("；")}`, { duration: 8000 });
    else {
      message.success(`${verb} ${result.saved.length} 个人脸`);
      await reconcileFaces();
    }
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    savingFaces.value = false;
  }
}
async function restoreFace(face: any) {
  if (navigationDisabled.value) return;
  savingFaces.value = true;
  try {
    await send(`/admin/faces/${face.id}/restore`, { revision: face.revision });
    message.success('人脸框已恢复');
    await loadCurrent();
  } catch (error) {
    message.error((error as Error).message);
  } finally {
    savingFaces.value = false;
  }
}
async function action(value: string) {
  if (actionsDisabled.value) return;
  const ids = [...actionIds.value];
  if (
    !await confirm(
      `重新检测${selected.value.length ? "所选" : "当前"} ${ids.length} 张图片（${ids.map((id) => "#" + id).join("、")}）？`,
    )
  )
    return;
  acting.value = true;
  try {
    await send("/admin/images/actions", { action: value, ids });
    selected.value = [];
    message.success('已提交重新检测');
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    acting.value = false;
  }
}
async function deleteImages(ids: number[]) {
  if (deleting.value || !ids.length || state.value === "trash") return;
  const targets = [...ids];
  deleting.value = true;
  let recycled = false;
  try {
    const preview = await send("/admin/images/recycle-preview", { ids: targets });
    if (!await confirm(
      `将共 ${preview.total} 张图片移入回收站？包含所选图片的所有重复版本，其中 ${preview.already_trashed} 张已在回收站。所选图片：${targets.map(id => "#" + id).join("、")}。将清理本地图片文件，保留缩略图、来源和审核记录；恢复时需要重新取得原文件。${dirty.value ? "未保存的编辑也会丢弃。" : ""}`,
    )) return;
    const result = await send("/admin/images/actions", {
      action: "delete", ids: targets, scope_token: preview.scope_token,
    });
    recycled = true;
    stopDrawing();
    sourceEdit.value = null;
    newPersonFace.value = null;
    boxPerson.value = null;
    facePeople.value = {};
    const affected = new Set<number>(result.ids);
    selected.value = selected.value.filter(id => !affected.has(id));
    const remaining = images.value.filter(image => !affected.has(image.id));
    total.value = Math.max(0, total.value - (images.value.length - remaining.length));
    images.value = remaining;
    current.value = Math.min(current.value, Math.max(0, images.value.length - 1));
    message.success(`已将 ${result.deleted} 张图片移入回收站`);
    if (result.cleanup_pending) message.warning("部分文件暂未清理，后台将自动重试");
    if (!images.value.length && state.value !== 'image') await loadImages(false, 1);
  } catch (e) {
    message.error(`${recycled ? "图片已移入回收站，但列表刷新失败：" : ""}${(e as Error).message}`);
  } finally {
    deleting.value = false;
  }
}

function stopDrawing() {
  drawing.value = false;
  box.value = "";
}
async function addBox() {
  if (!drawing.value || navigationDisabled.value || !active.value || !box.value) return;
  savingBox.value = true;
  try {
    await send(`/admin/images/${active.value.id}/faces`, {
      box: box.value.split(",").map(Number),
      person_id: boxPerson.value,
    });
    stopDrawing();
    message.success("人脸框已保存");
    await loadCurrent();
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    savingBox.value = false;
  }
}
function selectFacePerson(faceId: number, personId: number | null) {
  facePeople.value[faceId] = personId;
}
function undoFacePerson(faceId: number) {
  delete facePeople.value[faceId];
}
async function saveSource() {
  try {
    await send(`/admin/posts/${sourceEdit.value.id}`, sourceEdit.value, "PUT");
    store.invalidatePublisherCandidates();
    sourceEdit.value = null;
    await loadCurrent();
  } catch (e) {
    message.error((e as Error).message);
  }
}
async function refresh() {
  if ((dirty.value || Object.keys(facePeople.value).length) && !await confirm("有未保存的修改，确定刷新并放弃吗？")) return;
  const previousImageId = active.value?.id;
  stopDrawing();
  boxPerson.value = null;
  sourceEdit.value = null;
  newPersonFace.value = null;
  facePeople.value = {};
  await load();
  // A different representative already remounts the panel through its image ID.
  if (active.value?.id === previousImageId) feedbackRefreshVersion.value++;
}
onMounted(load);
</script>
<template>
  <nav class="review-views" aria-label="审核工作区">
    <router-link :aria-current="!suggestionsView ? 'page' : undefined" :to="{query: {...route.query, view: undefined}}">图片审核</router-link>
    <router-link :aria-current="suggestionsView ? 'page' : undefined" :to="{query: {...route.query, view: 'suggestions'}}">建议复核</router-link>
  </nav>
  <ReviewPackages v-if="suggestionsView" />
  <template v-else>
  <div class="review-toolbar">
    <div class="review-filter">
      <n-select
        aria-label="审核状态"
        :virtual-scroll="false"
        :disabled="savingBox || savingFaces || acting || deleting"
        v-model:value="state"
        :options="[
          ...(state === 'image' ? [{ value: 'image', label: '当前图片' }] : []),
          { value: 'review', label: '全部待审核' },
          { value: 'feedback', label: '用户反馈' },
          { value: 'unknown', label: '未知人物' },
          { value: 'repeated_person', label: '同一人物出现多次（待确认）' },
          { value: 'game_ineligible', label: '不能用于出题' },
          { value: 'no_faces', label: '无人脸' },
          { value: 'failed', label: '检测失败' },
          { value: 'incomplete', label: '来源待补全' },
          { value: 'pending', label: '等待检测' },
          { value: 'trash', label: '回收站' },
          { value: 'all', label: '全部在库图片' },
        ]"
      />
      <n-select v-if="state !== 'trash' && state !== 'image'" aria-label="审核图片排序"
        :value="sort" :options="sortOptions" :disabled="navigationDisabled" @update:value="changeSort" />
      <n-button v-if="state !== 'trash'" :disabled="navigationDisabled" @click="openFilters">
        {{ hasFilters(filter) ? '筛选（已启用）' : '筛选' }}
      </n-button>
      <span v-if="state !== 'trash'">{{
        selected.length
          ? `已选 ${selected.length} 张`
          : active
            ? `图片 #${active.id}`
            : "暂无图片"
      }}</span>
    </div>
    <div v-if="state !== 'trash'" class="review-actions">
      <n-button :disabled="navigationDisabled" @click="refresh">刷新</n-button>
      <n-button :disabled="actionsDisabled" @click="selected = selected.length === images.length ? [] : images.map(image => image.id)">
        {{ images.length && selected.length === images.length ? "取消全选" : pageCount > 1 ? "全选本页" : "全选" }}
      </n-button>
      <ReviewPackageExport :disabled="actionsDisabled" :ids="selected" :state="state" :filters="filterQuery"
        :image-id="state === 'image' ? active?.id : null" :total="state === 'image' ? images.length : total" />
      <n-button :disabled="actionsDisabled" @click="action('redetect')"
        >重新检测</n-button
      >
      <n-button class="stable-loading-button"
        type="error"
        secondary
        :disabled="actionsDisabled"
        :loading="deleting"
        :aria-label="selected.length ? '将所选图片及所有重复版本移入回收站' : '将当前图片移入回收站'"
        aria-keyshortcuts="d"
        @click="deleteImages(actionIds)"
        >{{ selected.length ? "回收所选图片" : "移入回收站" }}<kbd class="shortcut-key" aria-hidden="true">D</kbd></n-button
      >
    </div>
  </div>
  <n-modal v-model:show="showFilters">
    <div class="form-dialog" role="dialog" aria-modal="true" aria-label="筛选审核照片">
      <Filters v-model="draftFilter" hide-no-faces contained @clear="draftFilter = emptyFilter()" />
      <div class="form-actions">
        <n-button @click="showFilters = false">取消</n-button>
        <n-button type="primary" @click="applyFilters">应用筛选</n-button>
      </div>
    </div>
  </n-modal>
  <TrashReview v-if="state === 'trash'" />
  <template v-else>
  <n-alert v-if="error" type="error"
    >{{ error }}<n-button @click="load">重试</n-button></n-alert
  >
  <div class="loading-region" :aria-busy="loading">
  <LoadingOverlay :show="loading" label="正在加载审核项目…" />
  <div v-if="!error && !images.length" :style="{ visibility: loading ? 'hidden' : undefined }" class="empty-state">
    <h2>没有需要处理的照片</h2>
    <p>{{ hasFilters(filter) ? "没有符合当前筛选条件的照片，可调整或清空筛选" : "此分类中的项目已处理完毕，也可以切换其他状态" }}</p>
  </div>
  <div v-if="images.length && !error" class="review-workspace">
    <nav v-if="state !== 'image' && pageCount > 1" class="review-navigation review-pagination" aria-label="审核分页">
      <span class="muted">共 {{ total }} 组</span>
      <ListPagination :page="page" :page-count="pageCount" :disabled="navigationDisabled" @change="changePage" />
    </nav>
    <div :key="`strip:${page}`" ref="thumbnailStrip" class="review-strip">
      <div
        v-for="(image, i) in images"
        :key="image.group_id ?? image.id"
        :class="{ active: i === current }"
      >
        <n-checkbox
          :checked="selected.includes(image.id)"
          :aria-label="`选择图片（${image.id}）`"
          @update:checked="
            $event
              ? selected.push(image.id)
              : selected.splice(selected.indexOf(image.id), 1)
          "
        /><button
          @click="moveImage(i)"
          :disabled="navigationDisabled"
          :aria-label="`审核图片（${image.id}，共 ${image.member_count ?? 1} 个版本）`"
          :aria-current="i === current ? 'true' : undefined"
        >
          <img :data-thumbnail="`/api/v1/admin/media/${image.id}?thumbnail=true`" width="72" height="48" alt="" />#{{ image.id }}
        </button>
      </div>
    </div>
    <div v-if="active" class="review-main @container/review">
      <div class="review-heading">
        <div class="review-title">
          <h3>图片 #{{ active.id }} <span class="muted">· 共 {{ active.member_count ?? 1 }} 个版本</span></h3>
          <router-link v-if="active.group_id != null" :to="{ path: '/', query: { photo: active.group_id } }"
            target="_blank" rel="noopener" title="在新标签页打开图库">
            在图库查看<ArrowUpRight :size="15" aria-hidden="true" />
          </router-link>
          <router-link :to="{ path: '/admin/duplicates', query: { image: active.id } }">
            审核重复图片<span v-if="active.pending_duplicate_count"> · {{ active.pending_duplicate_count }} 组待审</span>
          </router-link>
        </div>
        <div class="review-navigation">
          <span class="muted">{{ current + 1 }} / {{ images.length }} 张</span>
          <n-button :disabled="navigationDisabled || current === 0" @click="moveImage(current - 1)" aria-label="上一张" aria-keyshortcuts="ArrowLeft"
            >上一张<kbd class="shortcut-key" aria-hidden="true">←</kbd></n-button
          >
          <n-button
            :disabled="navigationDisabled || current >= images.length - 1"
            @click="moveImage(current + 1)" aria-label="下一张" aria-keyshortcuts="ArrowRight"
            >下一张<kbd class="shortcut-key" aria-hidden="true">→</kbd></n-button
          >
        </div>
      </div>

      <n-alert v-if="reviewIssues.length" type="info" title="待审核问题">
        {{ reviewIssues.join("；") }}
      </n-alert>
      <div class="review-columns">
        <section ref="reviewPreview" class="review-preview" aria-label="图片与补框">
          <div
            class="review-stage"
            :style="{ '--review-image-ratio': active.width / active.height }"
          >
            <FaceBoxEditor
              :key="active.id"
              :image="editorImage"
              :boxes-hidden="boxesHidden"
              :selected-ids="showDeleted ? undefined : selectedFaceIds"
              :hovered-id="hoveredFaceId"
              :drawing="drawing"
              v-model="box"
              :disabled="navigationDisabled"
              @activate="activateFace"
            />
          </div>

          <n-alert v-if="active.error" type="error">{{ active.error }}</n-alert>
          <div class="review-box-controls">
            <PersonSelect
              v-if="box"
              v-model="boxPerson"
              accessible-label="为新框选择人物"
              :disabled="savingBox || savingFaces"
            />
            <div class="inline-form">
              <n-button
                class="select-none touch-none"
                :disabled="!editorImage.faces.length && !box"
                @pointerdown="hideBoxes"
                @pointerup="showBoxes"
                @pointercancel="showBoxes"
                @lostpointercapture="showBoxes"
                @contextmenu.prevent
                @keydown.space.enter.prevent="boxesHidden = true"
                @keyup.space.enter.prevent="showBoxes"
                @blur="showBoxes"
              >
                <template #icon><EyeOff :size="16" aria-hidden="true" /></template>隐藏人脸框
              </n-button>
              <n-button v-if="!drawing" :disabled="navigationDisabled" @click="drawing = true">
                <template #icon><Plus :size="16" /></template>框选人脸
              </n-button>
              <div v-else class="inline-form">
                <n-button v-if="box" type="primary"
                  :disabled="navigationDisabled"
                  :loading="savingBox"
                  @click="addBox"
                >
                  <template #icon><Save :size="16" /></template>保存人脸框
                </n-button>
                <n-button :disabled="navigationDisabled" @click="stopDrawing">
                  <template #icon><X :size="16" /></template>取消框选
                </n-button>
              </div>
            </div>
          </div>
        </section>
        <div class="review-details loading-region">
          <FeedbackPanel :key="`${active.id}:${feedbackRefreshVersion}`" :image-id="active.id" :pending-count="active.pending_feedback_count" admin group @changed="loadCurrent" />
          <section class="review-faces" aria-labelledby="review-faces-title">
            <div class="review-heading">
              <h3 id="review-faces-title">
                {{ showDeleted ? '已删除的人脸框' : '人脸审核' }} <span class="muted">（{{ editorImage.faces.length }}）</span>
              </h3>
              <div v-if="!showDeleted" class="face-batch-actions">
              <n-button class="stable-loading-button"
                type="primary"
                :disabled="actionsDisabled || !pendingFaces.length"
                :loading="savingFaces"
                :aria-label="selectedFaces.length ? '批量确认' : '全部确认'"
                aria-keyshortcuts="c"
                :title="selectedFaces.length ? '确认所选人脸的当前人物' : '确认当前显示的所有待确认人脸'"
                @click="batchEdit()"
                >{{ selectedFaces.length ? '批量确认' : '全部确认' }}<kbd class="shortcut-key" aria-hidden="true">C</kbd></n-button
              >
              <n-button v-if="selectedFaces.length" secondary type="error" :disabled="actionsDisabled" @click="batchEdit(true)">
                <template #icon><Trash2 :size="16" /></template>批量删除
              </n-button>
              </div>
              <n-button v-else :disabled="navigationDisabled" @click="toggleDeleted">返回人脸审核</n-button>
            </div>
            <div v-if="!showDeleted && (visibleFaces.length || deletedFaces.length)" class="face-list-tools">
              <n-checkbox v-if="visibleFaces.length" class="face-check" aria-label="全选人脸"
                :checked="selectedFaces.length === visibleFaces.length" :indeterminate="!!selectedFaces.length && selectedFaces.length < visibleFaces.length"
                :disabled="navigationDisabled" @update:checked="selectedFaceIds = $event ? visibleFaces.map(face => face.id) : []">
                {{ selectedFaces.length ? `已选 ${selectedFaces.length} 个` : '全选人脸' }}
              </n-checkbox>
              <n-button v-if="deletedFaces.length" text class="deleted-link" :disabled="navigationDisabled" @click="toggleDeleted">
                查看已删除（{{ deletedFaces.length }}）
              </n-button>
            </div>
            <template v-if="showDeleted">
              <div v-for="(face, index) in deletedFaces" :key="face.id" class="deleted-face"
                :id="`review-face-${face.id}`" tabindex="-1">
                <img class="face-crop" :src="`/api/v1/admin/faces/${face.id}/crop`" alt="" loading="lazy"
                  @pointerenter="hoveredFaceId = face.id" @pointerleave="hoveredFaceId = null" />
                <span>已删除 #{{ index + 1 }}</span>
                <n-button :disabled="navigationDisabled" :aria-label="`恢复人脸框 #${index + 1}`" @click="restoreFace(face)">
                  <template #icon><ArchiveRestore :size="16" /></template>恢复
                </n-button>
              </div>
            </template>
            <div
              v-for="(face, index) in showDeleted ? [] : visibleFaces"
              :key="face.id"
              class="face-review"
              :id="`review-face-${face.id}`" tabindex="-1"
            >
              <div class="face-identity">
                <img
                  class="face-crop"
                  :src="`/api/v1/admin/faces/${face.id}/crop`"
                  alt="目标人脸"
                  loading="lazy"
                  @pointerenter="hoveredFaceId = face.id" @pointerleave="hoveredFaceId = null"
                />
                <div class="face-selection">
                  <h4><n-checkbox :checked="selectedFaceIds.includes(face.id)" :disabled="navigationDisabled"
                    class="face-check" @update:checked="toggleFace(face.id, $event)">
                    人脸 #{{ index + 1 }}
                  </n-checkbox></h4>
                  <PersonSelect
                    :model-value="facePerson(face)"
                    :disabled="savingFaces"
                    :accessible-label="`人脸 #${index + 1} 的人物`"
                    @update:model-value="selectFacePerson(face.id, $event)"
                  />
                </div>
              </div>
              <div v-if="face.candidates.length" class="flex items-center gap-3 mt-2 min-w-0">
                <span :id="`similarity-${face.id}`" class="candidate-heading">匹配度</span>
                <n-radio-group
                  class="candidate-options"
                  role="radiogroup"
                  :aria-labelledby="`similarity-${face.id}`"
                  :name="`face-candidates-${face.id}`"
                  :value="facePerson(face)"
                  :disabled="savingFaces"
                  @update:value="selectFacePerson(face.id, $event)"
                  @focusin="revealCandidate"
                >
                  <n-radio
                    v-for="candidate in face.candidates"
                    :key="candidate.person_id"
                    :value="candidate.person_id"
                  >
                    {{ store.people.find((p) => p.id === candidate.person_id)?.name }}
                    <MatchScore class="ml-1" :score="candidate.score" />
                  </n-radio>
                </n-radio-group>
              </div>
              <div class="button-row">
                <n-button
                  type="primary"
                  secondary
                  :disabled="savingFaces || faceConfirmed(face)"
                  @click="edit(face)"
                  >确认</n-button
                >
                <n-button
                  :disabled="savingFaces || facePerson(face) === (face.person_id ?? null)"
                  @click="undoFacePerson(face.id)"
                  >撤销</n-button
                >
                <n-dropdown
                  trigger="hover"
                  :show="moreFace === face.id"
                  :disabled="savingFaces"
                  :options="faceMoreOptions(face)"
                  :menu-props="() => ({ role: 'menu' })"
                  @update:show="moreFace = $event ? face.id : moreFace === face.id ? null : moreFace"
                  @select="(key: string | number) => selectFaceMore(key, face)"
                  @clickoutside="moreFace = null"
                >
                  <n-button
                    :disabled="savingFaces"
                    aria-haspopup="menu"
                    :aria-expanded="moreFace === face.id"
                    @click="moreFace = face.id"
                    @keydown.down.prevent="moreFace = face.id"
                    @keydown.esc="moreFace = null"
                  >新增</n-button>
                </n-dropdown>
                <n-button type="error" secondary :disabled="savingFaces" @click="edit(face, true)"
                  >删除</n-button
                >
              </div>
            </div>
          </section>
          <section
            class="review-sources"
            aria-labelledby="review-sources-title"
          >
            <h3 id="review-sources-title">图片来源</h3>
            <p v-if="active.incomplete_image_ids?.length" class="hint">
              来源待补全：{{ active.incomplete_image_ids.map((id: number) => "#" + id).join("、") }}
            </p>
            <div
              v-for="source in active.sources"
              :key="source.id"
              class="person-row"
            >
              <span class="grow">
                <router-link v-if="source.key" aria-haspopup="dialog"
                  :to="{ query: { ...route.query, post: source.key }, state: detailEntryState(route) }">
                  {{ platformLabel(source.platform) }} · {{ store.publisherName(source) }}
                </router-link>
                <span v-else>{{ platformLabel(source.platform) }} · {{ store.publisherName(source) }}</span>
                · {{ dateLabel(source.published_at) }}
                <span v-if="source.image_ids?.length" class="hint source-members">图片 {{ source.image_ids.map((id: number) => "#" + id).join("、") }}</span>
              </span>
              <n-button @click="sourceEdit = { ...source }">补全 / 编辑</n-button>
            </div>
          </section>
        </div>
      </div>
    </div>
  </div>
  </div>
  <DetailDialogs v-if="detailOpen" />
  <n-modal :show="!!newPersonFace" @update:show="!$event && closeNewPerson()">
    <div
      class="form-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="face-person-title"
    >
      <h2 id="face-person-title">从人脸添加人物</h2>
      <template v-if="newPersonFace">
        <div class="new-person-preview">
          <img
            class="face-crop"
            :src="`/api/v1/admin/faces/${newPersonFace.id}/crop`"
            :alt="`人脸 #${newPersonFace.id}`"
          />
          <p>创建后，人脸 #{{ newPersonFace.id }} 将确认为这位人物</p>
        </div>
        <n-alert v-if="createError" type="error">{{ createError }}</n-alert>
        <form @submit.prevent="createPerson">
          <label class="field-label">
            <span>姓名 <span class="required">必填</span></span>
            <n-input
              v-model:value="newPersonName"
              placeholder="输入新人物姓名"
              maxlength="100"
              autofocus
              :disabled="creatingPerson"
            />
          </label>
          <PersonDetailsFields
            v-model:name-ja="newPersonNameJa"
            v-model:groups="newPersonGroups"
            v-model:accounts="newPersonAccounts"
            v-model:new-group="newGroup"
            :disabled="creatingPerson"
          />
          <n-checkbox
            v-model:checked="addReference"
            :disabled="creatingPerson || !newPersonFace.has_embedding"
            :aria-disabled="creatingPerson || !newPersonFace.has_embedding"
            >将此人脸作为参考图</n-checkbox
          >
          <p class="hint">
            {{
              newPersonFace.has_embedding
                ? "参考图用于自动匹配其他未知人脸"
                : "此人脸暂无有效特征，可先创建人物，再到人物管理中添加参考图"
            }}
          </p>
          <div class="form-actions">
            <n-button :disabled="creatingPerson" @click="closeNewPerson"
              >取消</n-button
            >
            <n-button class="stable-loading-button"
              type="primary"
              attr-type="submit"
              :loading="creatingPerson"
              :disabled="creatingPerson || !newPersonName.trim()"
              >创建并确认人脸</n-button
            >
          </div>
        </form>
      </template>
    </div>
  </n-modal>
  <n-modal :show="!!sourceEdit" @update:show="!$event && (sourceEdit = null)"
    ><div
      class="form-dialog"
      role="dialog"
      aria-modal="true"
      aria-label="编辑来源"
    >
      <h2>编辑来源</h2>
      <template v-if="sourceEdit">
        <label class="field-label"
          >发布者用户名<n-input v-model:value="sourceEdit.author" /></label
        ><label class="field-label"
          >账号昵称<n-input
            v-model:value="sourceEdit.author_name"
            placeholder="未关联人物时显示" /></label
        ><label class="field-label"
          >发布时间<LocalDateTime contained aria-label="发布时间"
            v-model="sourceEdit.published_at" /></label
        ><label class="field-label"
          >帖子链接<n-input v-model:value="sourceEdit.url" /></label
        ><label class="field-label"
          >正文<n-input v-model:value="sourceEdit.post_text" type="textarea"
        /></label>
        <div class="form-actions">
          <n-button @click="sourceEdit = null">取消</n-button
          ><n-button type="primary" @click="saveSource">保存来源</n-button>
        </div>
      </template>
    </div></n-modal
  >
  </template>
  </template>
</template>
<style scoped>
.review-title {
  @apply flex items-baseline flex-wrap gap-y-2 gap-x-4 min-w-0;
}
.review-title > a {
  @apply min-h-11 inline-flex items-center;
}
.review-toolbar :deep(.n-select) {
  width: 180px;
}
.button-row {
  @apply flex gap-2 flex-wrap mt-3;
}
.face-crop {
  width: 88px;
  height: 88px;
  object-fit: contain;
  float: right;
  margin: 0 0 12px 16px;
}
.review-views { display: flex; gap: 24px; margin-bottom: 20px; border-bottom: 1px solid var(--line); }
.review-views a { display: inline-flex; align-items: center; min-height: 44px; color: var(--muted); text-decoration: none; border-bottom: 2px solid transparent; }
.review-views a[aria-current="page"] { color: var(--accent); border-color: currentColor; font-weight: 600; }
.review-toolbar {
  @apply flex flex-wrap items-center justify-between gap-y-4 gap-x-6;
}
.review-filter,
.review-actions,
.review-navigation {
  @apply flex items-center flex-wrap gap-y-2 gap-x-3;
}
.review-filter > span {
  color: var(--muted);
  font-size: 13px;
}
.review-pagination {
  @apply justify-center tabular-nums;
}
.review-workspace {
  @apply mt-6 flex flex-col gap-6;
}
.review-strip {
  display: flex;
  gap: 8px;
  overflow: auto;
  padding: 4px 0 8px;
  border-bottom: 1px solid var(--line);
}
.review-strip > div {
  display: flex;
  padding: 4px;
  border: 2px solid transparent;
  flex-shrink: 0;
  align-items: center;
  border-radius: 6px;
}
.review-strip > div.active {
  border-color: var(--accent);
  background: var(--selection);
}
.review-strip :deep(.n-checkbox) {
  padding: 12px 8px;
}
.review-strip button {
  padding: 0;
  border: 0;
  background: none;
  color: var(--text);
  width: 72px;
  border-radius: 4px;
  font-size: 13px;
}
.review-strip img {
  @apply block w-18 h-12 object-contain mb-1;
}
.review-strip img:not([src]) {
  visibility: hidden;
}
.review-main {
  @apply min-w-0 flex flex-col gap-4;
}
.review-heading {
  @apply flex items-center justify-between flex-wrap gap-3;
}
.review-navigation > span {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.review-columns {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-items: start;
  gap: 24px;
}
.review-preview,
.review-details {
  min-width: 0;
}
.review-stage {
  display: flex;
  justify-content: center;
  align-items: center;
  padding: 16px;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 6px;
}
.review-stage :deep(.annotated-image) {
  width: min(100%, calc(52dvh * var(--review-image-ratio)));
  max-width: none;
}
.review-box-controls {
  @apply grid gap-3 mt-4;
}
.review-box-controls .inline-form {
  margin: 0;
  flex-wrap: wrap;
}
.review-details {
  @apply grid grid-cols-1 gap-6;
}
.face-review {
  border-bottom: 1px solid var(--line);
  padding: 16px 0;
}
.face-batch-actions, .face-list-tools {
  @apply flex items-center flex-wrap gap-2;
}
.face-list-tools {
  justify-content: space-between;
  border-bottom: 1px solid var(--line);
}
.face-check, .deleted-link {
  @apply min-h-11 items-center;
}
.deleted-face {
  display: grid;
  grid-template-columns: 56px minmax(0, 1fr) auto;
  gap: 12px;
  align-items: center;
  padding: 12px 0;
  border-bottom: 1px solid var(--line);
}
.deleted-face .face-crop {
  @apply w-14 h-14 m-0;
}
.face-identity {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr);
  align-items: start;
  gap: 12px;
}
.face-identity .face-crop {
  float: none;
  width: 72px;
  height: 72px;
  margin: 0;
  background: var(--panel);
}
.face-selection {
  @apply min-w-0 grid gap-2;
}
.face-selection h4 {
  margin: 0;
  font-size: 13px;
  font-weight: 550;
}
.candidate-heading {
  flex-shrink: 0;
  color: var(--muted);
  font-size: 13px;
}
.candidate-options {
  display: flex;
  flex: 1;
  min-width: 0;
  gap: 16px;
  overflow-x: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--muted) transparent;
  padding: 2px;
}
.candidate-options :deep(.n-radio) {
  @apply shrink-0 items-center min-h-11 m-0 whitespace-nowrap;
}
.candidate-options :deep(.n-radio:has(input:focus-visible)) {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
  border-radius: 4px;
}
.review-sources .person-row {
  align-items: start;
  flex-wrap: wrap;
  gap: 12px;
  padding: 16px 0;
}
.source-members {
  display: block;
  overflow-wrap: anywhere;
}
.review-sources .grow {
  flex-basis: 100%;
  overflow-wrap: anywhere;
}
@container review (min-width: 58.5rem) {
  .review-columns {
    grid-template-columns: minmax(0, 1fr) 336px;
  }
  .review-preview {
    @apply sticky top-22;
  }
}
@screen lt-sm {
  .review-toolbar,
  .review-filter {
    align-items: stretch;
  }
  .review-filter {
    flex: 1 1 100%;
    align-items: center;
    justify-content: space-between;
  }
  .review-workspace {
    @apply gap-4 mt-4;
  }
  .review-stage {
    padding: 8px;
  }
}
.new-person-preview {
  @apply flex items-center gap-4;
}
.new-person-preview .face-crop {
  float: none;
  flex-shrink: 0;
  margin: 0;
}
</style>
