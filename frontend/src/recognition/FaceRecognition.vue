<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue';
import { NButton, NSpin, NUpload, NUploadDragger, type UploadFileInfo } from 'naive-ui';
import { Check, ImagePlus, Images, ShieldCheck } from '@lucide/vue';
import { usePageTitle } from '../shared/page-title';
import RecognitionMatch from './RecognitionMatch.vue';
import PeopleMultiSelect from '../people/PeopleMultiSelect.vue';
import { useLibrary } from '../shared/store';
import type { components } from '../api/schema';

usePageTitle('人脸识别');
const SimilarImages = defineAsyncComponent(() => import('./SimilarImages.vue'));
type Face = components['schemas']['RecognitionFace'];
function centerX(face: Face) { return face.box[0] + face.box[2] / 2; }
const steps = [
  { label: '上传照片', title: '正在上传照片', hint: '上传完成后会自动排队' },
  { label: '等待处理', title: '照片已上传，正在排队', hint: '请保留此页面，无需再次提交' },
  { label: '识别照片', title: '正在识别照片', hint: '正在匹配人物并查找相似图片，结果会自动显示' },
] as const;
const phase = ref<0 | 1 | 2 | null>(null), reconnecting = ref(false);
const busy = computed(() => phase.value !== null);
const photoSize = ref<[number, number]>([1, 1]);
function measurePhoto(event: Event) {
  const image = event.currentTarget as HTMLImageElement;
  photoSize.value = [image.naturalWidth, image.naturalHeight];
}
const file = ref<File>(), preview = ref(''), message = ref('');
const results = ref<components['schemas']['RecognitionStatus']>();
const duplicates = computed(() => results.value?.duplicates ?? []);
const comparing = ref(false);
const library = useLibrary(), selectedPeople = ref<string[]>([]);
const peopleState = ref<'loading' | 'ready' | 'error'>('loading');
async function loadPeople() {
  peopleState.value = 'loading';
  try { await library.load(); peopleState.value = 'ready'; }
  catch { peopleState.value = 'error'; }
}
onMounted(() => {
  document.addEventListener('paste', pastePhoto);
  void loadPeople();
});
function selectPeople(values: string[]) {
  selectedPeople.value = values;
  results.value = undefined;
  if (file.value) message.value = '';
}
const faces = computed(() => results.value?.faces ?? []);
let timer: ReturnType<typeof setTimeout>, controller = new AbortController();
function reset() {
  clearTimeout(timer); controller.abort(); controller = new AbortController();
  if (preview.value) URL.revokeObjectURL(preview.value);
  results.value = undefined;
  comparing.value = false;
  preview.value = ''; phase.value = null; reconnecting.value = false; message.value = '';
}
const imageTypes = ['image/jpeg', 'image/png', 'image/webp'];
function selectPhoto(photo: File) {
  reset();
  if (photo.size > 10 * 1024 * 1024) {
    file.value = undefined;
    message.value = '图片超过 10 MiB';
    return;
  }
  file.value = photo;
  preview.value = URL.createObjectURL(photo);
}
function choose({ file: info }: { file: UploadFileInfo }) {
  if (info.file) selectPhoto(info.file);
  return false;
}
function pastePhoto(event: ClipboardEvent) {
  if (busy.value || comparing.value || event.defaultPrevented || !event.clipboardData) return;
  const target = event.target;
  if (target instanceof HTMLElement && (target.isContentEditable || target.closest('input, textarea, [role="textbox"], [role="dialog"]'))) return;
  const photo = Array.from(event.clipboardData.files).find(item => imageTypes.includes(item.type));
  if (photo) {
    event.preventDefault();
    selectPhoto(photo);
  }
}
async function poll(token: string, signal: AbortSignal) {
  try {
    const response = await fetch('/api/v1/face-recognition/status', { headers: { Authorization: `Bearer ${token}` }, signal, cache: 'no-store' });
    if (response.status >= 500 || response.status === 429) throw Error();
    const result = await response.json().catch(() => null);
    if (signal.aborted) return;
    reconnecting.value = false;
    if (!response.ok || !['queued', 'running'].includes(result?.status)) {
      phase.value = null;
      if (!response.ok) message.value = result?.detail || `查询失败（${response.status}）`;
      else if (result?.status === 'done' && Array.isArray(result.faces)) {
        result.faces.sort((left: Face, right: Face) => centerX(left) - centerX(right));
        results.value = result;
        message.value = faces.value.length ? `检测到 ${faces.value.length} 张人脸` : '未检测到人脸';
      } else message.value = result?.status === 'cancelled' ? '任务已取消，请重新提交' : '识别失败，请重新提交';
      return;
    }
    phase.value = result.status === 'queued' ? 1 : 2;
  } catch { if (signal.aborted) return; reconnecting.value = true; }
  timer = setTimeout(() => poll(token, signal), 3000);
}
async function submit() {
  if (!file.value || busy.value) return;
  const signal = controller.signal;
  phase.value = 0; reconnecting.value = false; message.value = '';
  try {
    const url = new URL('/api/v1/face-recognition', location.origin);
    for (const value of selectedPeople.value) url.searchParams.append('person_id', value.slice('person:'.length));
    const response = await fetch(url, { method: 'POST', headers: { 'X-Gallery-Request': '1' }, body: file.value, signal });
    const data = await response.json().catch(() => null);
    if (signal.aborted) return;
    if (!response.ok) {
      const retry = response.headers.get('Retry-After');
      const fallback = response.status === 503 ? '识别服务繁忙' : `提交失败（${response.status}）`;
      throw Error((data?.detail || fallback) + (retry && /^\d+$/.test(retry) ? `，请在 ${retry} 秒后重试` : '，请稍后重试'));
    }
    if (typeof data?.token !== 'string' || !data.token) throw Error('未收到有效的任务凭证，请重新提交');
    phase.value = 1; timer = setTimeout(() => poll(data.token, signal), 3000);
  } catch (error) { if (!signal.aborted) { phase.value = null; message.value = error instanceof Error ? error.message : '上传失败'; } }
}
onBeforeUnmount(() => {
  document.removeEventListener('paste', pastePhoto);
  reset();
});
</script>

<template>
  <main class="recognition" :class="{ paired: busy || results }">
    <header><h1>人脸识别</h1><p>上传一张照片，识别人脸并在公开图库中查找相似图片</p></header>
    <div class="workspace">
      <section class="photo" aria-label="识别照片">
        <div v-if="preview" class="stage"><div class="preview">
          <img :src="preview" alt="待识别照片" @load="measurePhoto">
          <span v-for="(face, index) in faces" :key="index" class="face-box" aria-hidden="true" :style="{ left: `${face.box[0]*100}%`, top: `${face.box[1]*100}%`, width: `${face.box[2]*100}%`, height: `${face.box[3]*100}%` }"><span class="box-number">#{{ index + 1 }}</span></span>
        </div></div>
        <div class="controls" :class="{ ready: preview }">
          <n-upload :default-upload="false" :show-file-list="false" :disabled="busy" :accept="imageTypes.join(',')" :input-props="{ 'aria-label': '选择图片' }" trigger-style="width: 100%" @before-upload="choose">
            <n-upload-dragger v-if="!preview" class="drop">
              <ImagePlus :size="36" :stroke-width="1.5" aria-hidden="true" />
              <strong>拖入或粘贴照片</strong>
              <n-button secondary type="primary">选择图片</n-button>
              <small>静态 JPEG、PNG 或 WebP<br>最大 10 MiB · 最多 2400 万像素</small>
            </n-upload-dragger>
            <n-button v-else :disabled="busy">更换照片</n-button>
          </n-upload>
          <p v-if="preview" class="filename">{{ file?.name }}</p>
        </div>
        <div class="mt-5 flex flex-col gap-3 sm:flex-row sm:items-start">
          <div class="scope">
            <div class="scope-label"><span>人物匹配范围</span><small v-if="selectedPeople.length">已选 {{ selectedPeople.length }} 位人物</small></div>
            <PeopleMultiSelect aria-label="匹配范围" placeholder="全部人物" :people="library.people" :groups="library.groups"
              :disabled="busy || peopleState !== 'ready' || !library.people.length" :model-value="selectedPeople" @update:model-value="selectPeople" />
            <p v-if="peopleState === 'error'" class="scope-note" role="status">人物列表未能加载 <n-button text @click="loadPeople">重试</n-button></p>
            <p v-else-if="peopleState === 'ready' && !library.people.length" class="scope-note">图库尚未添加人物</p>
          </div>
          <n-button v-if="preview" class="sm:mt-7" type="primary" :disabled="busy" @click="submit">开始识别</n-button>
        </div>
        <p class="status" role="status">{{ message }}</p>
        <p class="privacy"><ShieldCheck :size="18" aria-hidden="true" /><span>图片和识别结果不会长期保留，但请勿上传私密图片</span></p>
      </section>
      <aside v-if="phase !== null" class="waiting" aria-label="识别进度">
        <ol class="steps" aria-label="处理步骤">
          <li v-for="(step, index) in steps" :key="step.label" :class="{ reached: index <= phase }" :aria-current="index === phase ? 'step' : undefined">
            <span class="marker" aria-hidden="true"><Check v-if="index < phase" :size="14" />{{ index < phase ? '' : index + 1 }}</span>{{ step.label }}
          </li>
        </ol>
        <div class="waiting-copy" role="status" aria-atomic="true">
          <h2><n-spin :size="18" aria-hidden="true" />{{ reconnecting ? '正在重新连接' : steps[phase].title }}</h2>
          <p>{{ reconnecting ? '暂时无法查询进度，将自动重试，无需重新上传' : steps[phase].hint }}</p>
        </div>
      </aside>
      <aside v-else-if="results" class="results" aria-label="识别结果">
        <div class="result-heading">
          <h2>识别结果</h2>
          <n-button v-if="duplicates.length" secondary type="primary" aria-haspopup="dialog" @click="comparing = true">
            <template #icon><Images :size="18" aria-hidden="true" /></template>相似图片（{{ duplicates.length }}）
          </n-button>
        </div>
        <p v-if="results.duplicates_incomplete" class="scope-note" role="status">部分图片未能比对，可重新识别</p>
        <p v-if="!faces.length">未检测到人脸</p>
        <RecognitionMatch v-for="(face, index) in faces" :key="index" :number="index + 1" :photo="preview" :size="photoSize" :face="face" />
      </aside>
    </div>
  </main>
  <SimilarImages v-if="comparing && duplicates.length" :photo="preview" :size="photoSize" :matches="duplicates" @close="comparing = false" />
</template>
<style scoped>
.recognition { width: min(100%, 800px); margin-inline: auto; padding: clamp(24px, 5vw, 64px) clamp(16px, 4vw, 48px); }
.recognition.paired { width: min(100%, 1120px); }
header { margin-bottom: 24px; } h1, h2, h3, p { margin: 0; }
header p { @apply mt-1.5 text-muted; }
.paired .workspace { @apply grid grid-cols-1 items-start gap-6; }
.controls.ready { @apply flex items-center gap-3 mt-4; } .ready :deep(.n-upload) { width: auto; }
.drop { @apply grid justify-items-center content-center gap-3 min-h-60 md:min-h-70 bg-panel; }
.drop svg, small { color: var(--muted); } .drop strong { font-size: 18px; } small { font-size: 13px; }
.privacy { display: flex; gap: 8px; align-items: flex-start; margin-top: 20px; color: var(--muted); font-size: 13px; line-height: 1.6; }
.privacy svg { @apply flex-none mt-0.5; }
.filename, .match p { color: var(--muted); } .filename { font-size: 13px; overflow-wrap: anywhere; }
.photo { min-width: 0; }
.scope { @apply flex-1 min-w-0 grid gap-1.5; }
.scope-label { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; line-height: 22px; font-weight: 600; }
.scope-label small { font-weight: 400; }
.scope-note { color: var(--muted); font-size: 13px; }
.status:not(:empty) { margin-top: 12px; }
.stage { display: grid; place-items: center; overflow: hidden; background: var(--panel); border: 1px solid var(--line); border-radius: 8px; }
.preview { position: relative; width: fit-content; max-width: 100%; overflow: hidden; }
.preview img { display: block; max-width: 100%; max-height: 65vh; }
aside { min-width: 0; } aside h2 { font-size: 20px; }
.results { display: grid; grid-template-columns: max-content minmax(0, max-content) max-content minmax(0, 1fr); container-type: inline-size; }
.result-heading, .results > p { grid-column: 1 / -1; }
.result-heading { @apply flex items-center justify-between gap-2 flex-wrap; }
.result-heading .n-button { @apply min-h-11 px-3; }
.results > p { margin-top: 8px; }
.match { padding-block: 16px; border-bottom: 1px solid var(--line); }
h3 { font-size: 16px; }
@screen md { .paired .workspace { grid-template-columns: minmax(0, 1.5fr) minmax(260px, 1fr); gap: 32px; } }
.waiting { padding: 20px; border: 1px solid var(--line); border-radius: 8px; background: var(--panel); }
.steps { --marker-size: 24px; display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; margin: 0; padding: 0; }
.steps li { position: relative; display: grid; justify-items: center; gap: 6px; font-size: 13px; color: var(--muted); }
.steps li:not(:last-child)::after { content: ''; position: absolute; top: calc(var(--marker-size) / 2); left: calc(50% + var(--marker-size) / 2); width: calc(100% - var(--marker-size)); border-top: 1px solid var(--line); }
.steps .marker { display: grid; place-items: center; box-sizing: border-box; width: var(--marker-size); height: var(--marker-size); border: 1px solid var(--line); border-radius: 50%; font-variant-numeric: tabular-nums; }
.steps .reached { color: var(--accent); } .reached .marker { background: var(--selection); border-color: currentColor; }
.steps [aria-current=step] { font-weight: 650; } .steps [aria-current=step] .marker { background: var(--accent); color: var(--panel); border-color: transparent; }
.waiting-copy { margin-top: 20px; padding-top: 16px; border-top: 1px solid var(--line); } .waiting-copy p { @apply mt-1 text-muted; }
.waiting-copy h2 { @apply flex items-center gap-2; }
@screen lt-md { .recognition:has(.waiting) .stage img { max-height: 40vh; } }
</style>
