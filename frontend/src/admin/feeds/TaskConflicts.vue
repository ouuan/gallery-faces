<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue';
import { NButton, NCard, NCheckbox, NCheckboxGroup, NModal, NRadio, NRadioGroup } from 'naive-ui';
import { dateLabel } from '../../api/api';
import type { components } from '../../api/schema';
import { taskSubtypeLabels } from '../task-types';
import { describeScope } from './feed-scope';
import { formatHashtags } from './HashtagField.vue';

type Conflict = components['schemas']['TaskConflict'];
type Resolution = components['schemas']['Resolution'];
type Choice = 'skip' | 'replace' | 'keep';
const options = ref<{ conflict: Conflict; choice: Choice; ids: number[]; selected: number[] }[]>([]);
const refreshed = ref(false);
const statuses: Record<string, string> = { queued: '排队中', running: '执行中', failed: '失败', cancelled: '已取消' };
const invalid = computed(() => options.value.some(o => o.choice === 'replace' && !o.selected.length));
let finish: ((choices: (Resolution | null)[]) => void) | undefined;

function choose(conflicts: Conflict[], changed = false) {
  if (finish) close();
  refreshed.value = changed;
  options.value = conflicts.map(conflict => {
    const ids = conflict.existing.map(row => row.id!);
    return { conflict, choice: 'skip', ids, selected: [...ids] };
  });
  return new Promise<(Resolution | null)[]>(resolve => { finish = resolve; });
}
function replaceAll() {
  for (const item of options.value) {
    item.choice = 'replace';
    item.selected = [...item.ids];
  }
}
function close(confirm = false) {
  finish?.(options.value.map(item => !confirm || item.choice === 'skip' ? null : {
    confirmed_ids: item.ids, replace_ids: item.choice === 'replace' ? item.selected : [],
  }));
  finish = undefined;
  options.value = [];
}
onBeforeUnmount(() => close());
defineExpose({ choose });
</script>

<template>
  <n-modal :show="!!options.length" @update:show="!$event && close()">
    <n-card class="conflict-dialog" role="dialog" aria-modal="true" aria-label="任务冲突" title="任务冲突"
      closable @close="close()" :content-style="{ overflow: 'auto' }">
      <p v-if="refreshed" role="alert" class="error-text">活动任务已变化，请重新选择</p>
      <div class="conflict-intro">
        <span>替换会取消所选任务，已入库照片会保留</span>
        <n-button v-if="options.length > 1" @click="replaceAll">全部替换</n-button>
      </div>
      <section v-for="(item, index) in options" :key="item.conflict.url" :aria-label="item.conflict.url">
        <h3>{{ item.conflict.url }}</h3>
        <div v-for="(task, i) in [item.conflict.requested, ...item.conflict.existing]" :key="i" class="task-line">
          <div>
            <strong>{{ i ? '已有任务' : task.id ? '本次重试' : '本次请求' }}{{ task.id ? ' #' + task.id : '' }}</strong>
            <div>{{ taskSubtypeLabels[task.subtype] }}</div>
          </div>
          <div>
            <div>开始（含）{{ task.start ? dateLabel(task.start) : '不限' }}</div>
            <div>结束（不含）{{ task.end ? dateLabel(task.end) : '不限' }}</div>
          </div>
          <div>
            <div>{{ describeScope(task.scope) || '默认范围' }}</div>
            <div>标签 {{ formatHashtags(task.hashtags) || '不限' }}</div>
          </div>
          <div>
            <div>{{ [statuses[task.status], task.stage].filter(Boolean).join(' · ') }}</div>
            <div>已处理 {{ task.done }} · 已入库 {{ task.imported }}</div>
          </div>
        </div>
        <n-radio-group v-model:value="item.choice" :name="'conflict-' + index" :aria-label="item.conflict.url">
          <n-radio value="skip">放弃新任务</n-radio>
          <n-radio value="replace">替换原任务</n-radio>
          <n-radio v-if="item.conflict.kind === 'download'" value="keep">保留原任务并新建</n-radio>
        </n-radio-group>
        <n-checkbox-group v-if="item.choice === 'replace' && item.ids.length > 1" v-model:value="item.selected">
          <n-checkbox v-for="id in item.ids" :key="id" :value="id">替换 #{{ id }}</n-checkbox>
          <span v-if="!item.selected.length" class="error-text">请选择要替换的任务</span>
        </n-checkbox-group>
      </section>
      <template #footer>
        <div class="actions">
          <n-button @click="close()">取消</n-button>
          <n-button type="primary" :disabled="invalid" @click="close(true)">确认选择</n-button>
        </div>
      </template>
    </n-card>
  </n-modal>
</template>

<style scoped>
.conflict-dialog { width: min(960px, calc(100vw - 24px)); max-height: 92dvh; overflow-wrap: anywhere; }
.conflict-intro, .actions, .n-radio-group, .n-checkbox-group { display: flex; align-items: center; gap: 0 20px; flex-wrap: wrap; }
.conflict-intro { justify-content: space-between; color: var(--muted); row-gap: 8px; }
.actions { justify-content: flex-end; gap: 12px; }
.n-radio, .n-checkbox { align-items: center; min-height: 44px; }
h3 { font-size: 1rem; margin: 20px 0 8px; }
.task-line { display: grid; grid-template-columns: 1fr 1.65fr 1.2fr 1.2fr; gap: 4px 16px; padding-block: 12px;
  border-block-start: 1px solid var(--line); font-variant-numeric: tabular-nums; }
.task-line:first-of-type strong { color: var(--accent); }
@media (max-width: 900px) {
  .task-line { grid-template-columns: 1fr 1.6fr; }
}
@media (max-width: 540px) {
  .task-line { grid-template-columns: 1fr; }
  .task-line > div { display: flex; flex-wrap: wrap; column-gap: 12px; }
}
</style>
