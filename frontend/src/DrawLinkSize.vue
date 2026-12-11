<script setup lang="ts">
import { computed, ref } from 'vue';
import { Copy, ExternalLink, Link } from '@lucide/vue';
import { NButton, NInputNumber, NModal, useMessage } from 'naive-ui';

const props = defineProps<{ href: string }>();
const show = ref(false), width = ref<number | null>(null), height = ref<number | null>(null);
const message = useMessage();
const url = computed(() => {
  const link = new URL(props.href, document.baseURI);
  if (width.value !== null) link.searchParams.set('width', String(width.value));
  if (height.value !== null) link.searchParams.set('height', String(height.value));
  return link.href;
});
const sizeHint = computed(() => {
  if (width.value !== null && height.value !== null) {
    return `目标尺寸 ${width.value} × ${height.value} px：先按此比例裁剪，再按需缩小，不会放大`;
  }
  if (width.value !== null) {
    return `宽度目标 ${width.value} px：保留全图，按需缩小，不会放大`;
  }
  if (height.value !== null) {
    return `高度目标 ${height.value} px：保留全图，按需缩小，不会放大`;
  }
  return '未填写尺寸：返回原图，不裁剪、不缩放';
});
async function copy() {
  try { await navigator.clipboard.writeText(url.value); message.success('链接已复制'); }
  catch { message.error('复制失败，请检查浏览器剪贴板权限'); }
}
function openSettings(event: MouseEvent) {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  show.value = true;
}
</script>

<template>
  <a class="draw-direct-link" :href="href" aria-haspopup="dialog" @click="openSettings"><Link :size="17" aria-hidden="true" />图片直链</a>
  <n-modal v-model:show="show" preset="card" title="直链目标尺寸" aria-label="直链目标尺寸" close-focusable
    style="width: min(420px, calc(100vw - 32px)); max-height: 90dvh" :content-style="{ minHeight: 0, overflowY: 'auto' }">
    <div class="dimensions">
      <label>宽度（px）<n-input-number v-model:value="width" :min="1" :max="10000" :precision="0" placeholder="不限" :input-props="{ 'aria-label': '宽度（px）', inputmode: 'numeric' }" /></label>
      <label>高度（px）<n-input-number v-model:value="height" :min="1" :max="10000" :precision="0" placeholder="不限" :input-props="{ 'aria-label': '高度（px）', inputmode: 'numeric' }" /></label>
    </div>
    <p class="size-hint muted">{{ sizeHint }}</p>
    <template #footer>
      <div class="link-actions">
        <n-button tag="a" :href="url" target="_blank" rel="noopener" aria-label="打开图片直链"><template #icon><ExternalLink aria-hidden="true" /></template>打开链接</n-button>
        <n-button type="primary" @click="copy"><template #icon><Copy aria-hidden="true" /></template>复制链接</n-button>
      </div>
    </template>
  </n-modal>
</template>

<style scoped>
.draw-direct-link { display: inline-flex; align-items: center; gap: 6px; color: inherit; }
.dimensions { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 7rem), 1fr)); gap: 12px; }
.dimensions label { display: grid; min-width: 0; gap: 4px; }
.size-hint { margin: 8px 0 16px; }
.link-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; }
</style>
