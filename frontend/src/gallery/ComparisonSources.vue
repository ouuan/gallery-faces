<script setup lang="ts">
import { computed } from 'vue';
import { platformLabel, type Source } from '../api/api';
import { useLibrary } from '../shared/store';

const props = defineProps<{ sources: Source[] }>();
const emit = defineEmits<{ open: [key: string] }>();
const store = useLibrary();
const posts = computed(() => new Map(props.sources.map(source => [source.key ?? `${source.platform}:record:${source.id}`, source])));
const formatter = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' });
function day(value: string) {
  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp) ? formatter.format(timestamp) : '缺少日期';
}
</script>
<template>
  <div class="comparison-sources">
    <button v-for="[key, source] in posts" :key="key" type="button" aria-haspopup="dialog" @click="emit('open', key)">
      {{ platformLabel(source.platform) }} · {{ store.publisherName(source) }} · <time :datetime="source.published_at">{{ day(source.published_at) }}</time>
    </button>
    <span v-if="!posts.size" class="muted">暂无来源</span>
  </div>
</template>
<style scoped>
.comparison-sources { max-height: min(16dvh, 7rem); overflow-y: auto; overscroll-behavior: contain; }
button { display: block; width: 100%; padding: 5px 0; border: 0; background: none; color: var(--accent); font: inherit; text-align: start; cursor: pointer; overflow-wrap: anywhere; }
button:hover, button:focus-visible { text-decoration: underline; text-underline-offset: 3px; }
button:focus-visible { outline-offset: -2px; }
time { white-space: nowrap; }
</style>
