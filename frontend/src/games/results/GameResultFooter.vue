<script setup lang="ts">
import type { RouteLocationRaw } from 'vue-router';
import GameShareCode from '../GameShareCode.vue';

defineProps<{ summary: string; shareTo?: RouteLocationRaw }>();
</script>

<template>
  <div class="mt-5 flex items-start gap-4">
    <div class="grid min-w-0 flex-1 gap-4">
      <p class="m-0 leading-[1.6] text-muted"><strong class="block mb-1 text-ink sm:inline sm:mb-0 sm:me-1">本局规则</strong> {{ summary }}</p>
      <slot />
    </div>
    <GameShareCode v-if="shareTo" :to="shareTo" label="开局链接" />
  </div>
</template>
