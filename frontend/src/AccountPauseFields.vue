<script setup lang="ts">
import { NInputNumber } from 'naive-ui';

const round = defineModel<number | null>('round', { required: true });
const limit = defineModel<number | null>('limit', { required: true });
defineProps<{ batch?: boolean }>();
</script>

<template>
  <fieldset class="pause-fields">
    <legend>下载暂停时长</legend>
    <label class="field-label">每轮下载结束后（分钟）<n-input-number v-model:value="round" :min="0" :max="10080" :validator="Number.isInteger"
      :placeholder="batch ? '保留原值' : '输入分钟数'" :input-props="{ 'aria-label': '每轮下载结束后（分钟）' }" /></label>
    <label class="field-label">遇到平台限流后（分钟）<n-input-number v-model:value="limit" :min="0" :max="10080" :validator="Number.isInteger"
      :placeholder="batch ? '保留原值' : '输入分钟数'" :input-props="{ 'aria-label': '遇到平台限流后（分钟）' }" /></label>
    <p class="hint">0 表示关闭该项。<template v-if="batch">留空则保留各账号原值。</template></p>
  </fieldset>
</template>

<style scoped>
.pause-fields { display: grid; gap: 8px; }
.pause-fields label, .pause-fields p { margin: 0; }
</style>
