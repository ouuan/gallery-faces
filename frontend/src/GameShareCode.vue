<script setup lang="ts">
import { computed } from 'vue';
import { useRouter, type RouteLocationRaw } from 'vue-router';
import { NQrCode } from 'naive-ui';
import { compactQrRoute } from './game-qr-routes';

const props = defineProps<{ to: RouteLocationRaw; label: string }>();
const router = useRouter();
const url = computed(() => {
  const { path, query } = router.resolve(props.to);
  const target = new URL(router.resolve(compactQrRoute(path, query)).href, document.baseURI);
  return target.origin.toUpperCase() + target.pathname;
});
const fits = computed(() => url.value.length <= (/^[0-9A-Z $%*+./:-]+$/.test(url.value) ? 3391 : 2331));
</script>

<template>
  <router-link v-if="fits" class="share-code inline-flex flex-none" :to="to" :aria-label="label" :title="label">
    <NQrCode :value="url" type="svg" :size="96" :padding="0" background-color="transparent" color="var(--text)" error-correction-level="M" aria-hidden="true" />
  </router-link>
</template>

<style scoped>
.share-code {
  --qr-quiet-zone: 12px;
  padding: var(--qr-quiet-zone);
  margin-top: calc(4px - var(--qr-quiet-zone));
}
@screen lt-sm {
  .share-code :deep(.n-qr-code), .share-code :deep(svg) { max-width: 80px; max-height: 80px; }
}
</style>
