<script setup lang="ts">
import { ExternalLink } from '@lucide/vue';
import { computed } from 'vue';
import { useRoute } from 'vue-router';
import { detailEntryState } from './detail-navigation';
import { NButton } from 'naive-ui';
import { dateLabel, platformLabel, type DetailSource, type Photo } from '../api/api';
import { useLibrary } from '../shared/store';
import { t } from '../shared/locale';
import SourceText from './SourceText.vue';

const props = defineProps<{ detail: Photo; query: Record<string, string>; inlinePost?: boolean; newTab?: boolean; compareVersion?: (id?: number) => void }>();
const store = useLibrary();
const route = useRoute();
const versions = computed(() => new Map(props.detail.members?.map((member, index) => [member.id, index + 1])));
function resolutions(source: DetailSource) {
  const sizes = source.images.map(image => `${image.width} × ${image.height}`);
  const interactive = props.compareVersion && versions.value.size > 1;
  return source.images.flatMap((image, index) => {
    const size = sizes[index], version = versions.value.get(image.image_id);
    if (!interactive && sizes.indexOf(size) !== index) return [];
    const repeated = interactive && sizes.indexOf(size) !== sizes.lastIndexOf(size);
    return [{ id: image.image_id, label: repeated ? `${size}（版本 ${version}）` : size,
      comparable: interactive && version !== undefined && image.image_id !== props.detail.image_id }];
  });
}
function postLink(key: string) {
  const state = detailEntryState(route);
  return props.inlinePost ? { path: route.path, query: { ...props.query, ...route.query, photo: undefined, post: key }, state }
    : { name: 'gallery-post', params: { key }, query: props.query, state };
}
function coauthorLabel(coauthor: { username: string; full_name?: string | null }) {
  const name = coauthor.full_name?.trim();
  const username = coauthor.username?.trim();
  return name && username ? `${name} (@${username})` : name || (username ? `@${username}` : "");
}
</script>
<template>
    <section aria-label="图片来源">
      <div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1"><h2 class="detail-sources-heading">来源 · {{ detail.source_count }}</h2>
        <n-button v-if="compareVersion && versions.size > 1" text type="primary" class="min-h-11" aria-haspopup="dialog" @click="compareVersion()">对比来源图片（{{ versions.size }}）</n-button>
      </div>
      <div v-for="source in detail.sources" :key="source.id" class="source-block">
        <header class="source-header">
          <h3>
            <router-link class="source-title-link" :target="newTab ? '_blank' : undefined" :rel="newTab ? 'noopener noreferrer' : undefined" :to="postLink(source.key ?? `${source.platform}:record:${source.id}`)">
              <span>{{ platformLabel(source.platform) }} · {{ store.publisherName(source) }}</span>
            </router-link><a class="icon-link" :href="source.url" target="_blank" rel="noopener noreferrer" title="打开原帖" aria-label="打开原帖"><ExternalLink :size="16" aria-hidden="true" /></a>
          </h3>
          <div class="source-meta">
            <time :datetime="source.published_at">{{ dateLabel(source.published_at) }}</time>
            <span v-if="source.images?.length" class="source-resolution">
              <span aria-hidden="true">·</span>
              <span><template v-for="(resolution, index) in resolutions(source)" :key="resolution.id">
                <template v-if="index">、</template><button v-if="resolution.comparable" type="button" class="border-0 bg-transparent p-0 text-accent underline underline-offset-3" aria-haspopup="dialog"
                  :aria-label="`对比默认版本与 ${resolution.label}`" @click="compareVersion?.(resolution.id)">{{ resolution.label }}</button><template v-else>{{ resolution.label }}</template>
              </template></span>
            </span>
          </div>
          <div v-if="source.coauthors?.length" class="source-coauthors">
            <strong>{{ t("共同作者") }}</strong>
            <span>{{ source.coauthors.map(coauthorLabel).filter(Boolean).join("、") }}</span>
          </div>
        </header>
        <SourceText :text="source.post_text" />
      </div>
    </section>
</template>

<style scoped>
.detail-sidebar .source-title-link {
  @apply inline-flex max-w-full items-center gap-1 min-h-11;
}
.detail-sidebar .source-title-link span {
  min-width: 0;
}
.detail-sidebar .detail-sources-heading {
  font-size: 16px;
}
.detail-sidebar .source-block {
  display: grid;
  gap: 8px;
  padding: 12px 0;
  border-bottom: 1px solid var(--line);
}
.detail-sidebar .source-header {
  @apply grid gap-0;
}
.source-header h3 { @apply flex items-center gap-1; }
.source-header h3 .source-title-link { min-width: 0; }
.detail-sidebar .source-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  color: var(--muted);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.detail-sidebar .source-resolution {
  @apply inline-flex items-baseline gap-2 min-w-0;
}
.detail-sidebar .source-meta time {
  white-space: nowrap;
}
.detail-sidebar .source-coauthors {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  color: var(--muted);
  font-size: 13px;
  overflow-wrap: anywhere;
}
.detail-sidebar .source-coauthors strong {
  @apply text-ink font-semibold;
}
</style>
