<script setup lang="ts">
import { computed, ref } from 'vue';
import { SlidersHorizontal } from '@lucide/vue';
import { NButton, NDrawer, NDrawerContent } from 'naive-ui';
import { rangeError } from '../shared/date-range';
import { clearFilters, hasFilters, type Filter } from './filters';
import { translate, type Locale } from '../shared/locale';
import Filters from './Filters.vue';

const props = withDefaults(defineProps<{
  modelValue: Filter;
  language?: Locale;
  buttonClass?: string;
}>(), {
  language: 'zh',
});
const emit = defineEmits<{
  apply: [filter: Filter];
  open: [];
  close: [];
}>();
const show = ref(false);
const draft = ref<Filter>(cloneFilter(props.modelValue));
const buttonText = computed(() => translate(hasFilters(props.modelValue) ? '已筛选' : '筛选', props.language));
const invalidRange = computed(() => !!rangeError(draft.value.start, draft.value.end));

function cloneFilter(filter: Filter): Filter {
  return { ...filter, people: [...filter.people], publishers: [...filter.publishers] };
}
function open() {
  draft.value = cloneFilter(props.modelValue);
  show.value = true;
  emit('open');
}
function apply() {
  if (!show.value || invalidRange.value) return;
  show.value = false;
  emit('apply', cloneFilter(draft.value));
  emit('close');
}
function updateShow(value: boolean) {
  if (value) show.value = true;
  else apply();
}
</script>

<template>
  <n-button :class="buttonClass" @click="open">
    <template #icon><SlidersHorizontal /></template>
    {{ buttonText }}
  </n-button>
  <n-drawer :show="show" placement="left" width="min(340px, 100vw)" :aria-label="translate('筛选照片', language)" @update:show="updateShow">
    <n-drawer-content :aria-label="translate('筛选照片', language)">
      <Filters v-model="draft" contained @clear="draft = clearFilters(draft)" />
      <template #footer>
        <n-button type="primary" block :disabled="invalidRange" @click="apply">{{ translate('应用筛选', language) }}</n-button>
      </template>
    </n-drawer-content>
  </n-drawer>
</template>
