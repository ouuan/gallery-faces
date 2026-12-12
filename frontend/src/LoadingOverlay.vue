<script setup lang="ts">
import { t, ja } from "./locale";
import { NSpin } from "naive-ui";
withDefaults(defineProps<{ show: boolean; label?: string; center?: boolean; error?: boolean }>(), {
  label: t("正在加载…"),
});
</script>
<template>
  <div v-if="show" class="absolute z-2 pointer-events-none" :class="center ? 'inset-0 flex items-center justify-center' : 'loading-corner'" role="status" aria-live="polite">
    <span class="inline-flex items-center gap-2 rounded-[6px] bg-panel px-2.5 py-1.5 text-muted text-[13px] wrap-anywhere"><n-spin v-if="!error" :size="16" aria-hidden="true" />{{ label }}</span>
  </div>
</template>

<style scoped>
.loading-corner { inset: 8px 8px auto auto; max-width: calc(100% - 16px); }
</style>
