<script setup lang="ts">
import { ref } from 'vue';
import { NButton, useMessage } from 'naive-ui';
import { Copy, Download } from '@lucide/vue';
import { useRouter, type RouteLocationRaw } from 'vue-router';
import GameFilterSummary from './GameFilterSummary.vue';
import GameResultFooter from './GameResultFooter.vue';
import type { Filter } from './filters';

const props = defineProps<{ gameName: string; rules: string; filter: Filter; setupRoute: RouteLocationRaw; lines: string[]; labelledBy: string; role?: 'group' | 'region' }>();
const card = ref<HTMLElement | null>(null);
const filterSummary = ref<InstanceType<typeof GameFilterSummary> | null>(null);
const saving = ref(false), manualCopy = ref('');
const router = useRouter(), message = useMessage();
async function saveImage() {
  if (!card.value || saving.value) return;
  saving.value = true;
  try {
    const { toBlob } = await import('html-to-image');
    await document.fonts.ready;
    const blob = await toBlob(card.value, { pixelRatio: 2, style: { margin: '0' } });
    if (!blob) throw new Error();
    const download = document.createElement('a');
    download.href = URL.createObjectURL(blob);
    download.download = `${props.gameName}-本局战绩.png`;
    download.click();
    window.setTimeout(() => URL.revokeObjectURL(download.href), 30000);
  } catch {
    message.error('图片生成失败，请重试');
  } finally {
    saving.value = false;
  }
}

async function copyResult() {
  if (!filterSummary.value) return;
  const link = new URL(router.resolve(props.setupRoute).href, document.baseURI);
  const text = [...props.lines, props.rules, `出题筛选 · ${filterSummary.value.shareText}`, `按此规则挑战 ${link.href}`].join('\n');
  try {
    await navigator.clipboard.writeText(text);
    manualCopy.value = '';
    message.success('战绩已复制');
  } catch {
    manualCopy.value = text;
    message.info('请选中下方战绩文字复制');
  }
}
</script>

<template>
  <section ref="card" class="result-card" :aria-labelledby="labelledBy" :role="role">
    <slot />
    <GameResultFooter :summary="rules" :share-to="setupRoute">
      <GameFilterSummary ref="filterSummary" :filter="filter" />
    </GameResultFooter>
  </section>
  <div class="result-actions">
    <n-button :loading="saving" @click="saveImage"><template #icon><Download :size="17" aria-hidden="true" /></template>保存图片</n-button>
    <n-button @click="copyResult"><template #icon><Copy :size="17" aria-hidden="true" /></template>复制战绩</n-button>
    <slot name="actions" />
  </div>
  <textarea v-if="manualCopy" class="copy-text" aria-label="可复制的战绩" readonly :value="manualCopy" @focus="($event.target as HTMLTextAreaElement).select()" />
</template>

<style scoped>
.result-card { margin-top: 12px; padding: clamp(18px, 4vw, 36px); border: 1px solid var(--line); border-radius: 16px; background: linear-gradient(145deg, color-mix(in srgb, var(--selection) 55%, var(--panel)), var(--panel) 50%); font-variant-numeric: tabular-nums; }
.result-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-block: 16px 28px; }
.result-actions .n-button { min-height: 44px; }
.copy-text { box-sizing: border-box; width: 100%; min-height: 8rem; }
@media (max-width: 600px) {
  .result-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
