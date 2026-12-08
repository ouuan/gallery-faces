<script setup lang="ts">
import { NInputNumber, NSwitch } from 'naive-ui';
import type { Settings } from './use-game-room';
import FaceDisplayMode from './FaceDisplayMode.vue';
import GameRoundLimit from './GameRoundLimit.vue';
const model = defineModel<Settings>({ required: true });
defineProps<{ history?: boolean; solo?: boolean }>();
</script>
<template>
  <div class="room-settings"><h3>题图</h3>
    <FaceDisplayMode :crop-only="history" :model-value="model" @update:model-value="value => model = { ...model, ...value }" />
    <h3>局数与时间</h3><GameRoundLimit :limit="model.round_limit" :single-life="model.single_life" :allow-life="!history" @change="(round_limit, single_life) => model = { ...model, round_limit, single_life }" />
    <div class="timing">
    <label>每题答题时间（秒）<n-input-number aria-label="每题答题时间" :value="model.answer_seconds" :min="3" :max="300" @update:value="value => model = { ...model, answer_seconds: value ?? 15 }" /></label>
    </div><h3 v-if="!solo">房间规则</h3><div v-if="!solo" class="timing">
    <label v-if="!solo">切题秒数（0 关闭）<n-input-number aria-label="自动切题等待" :value="model.continue_seconds" :min="0" :max="300" @update:value="value => model = { ...model, continue_seconds: value ?? 0 }" /></label>
    </div>
    <label v-if="!solo" class="display"><span><n-switch aria-label="允许中途加入" :aria-disabled="model.single_life" :disabled="model.single_life" :value="!model.single_life && model.allow_late_join" @update:value="value => model = { ...model, allow_late_join: value }" /> 允许中途加入</span></label>
  </div>
</template>
<style scoped>
.room-settings { display: grid; align-self: start; gap: 12px; border: 0; padding: 0; min-width: 0; margin: 0; }
h3 { font-size: 16px; margin: 6px 0 0; }
.timing { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 9rem), 1fr)); align-items: end; gap: 12px; }
label { display: grid; gap: 4px; }
.display span { display: flex; align-items: center; gap: 8px; min-height: 44px; }
@media (max-width: 599px) {
  .room-settings { gap: 8px; }
}
</style>
