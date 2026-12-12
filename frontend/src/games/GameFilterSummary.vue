<script setup lang="ts">
import { computed, watch } from 'vue';
import { dateLabel, platformLabel } from '../api/api';
import type { Filter } from '../filters/filters';
import { peopleOptions, pickerIndex } from '../people/people-cascader';
import { useLibrary } from '../shared/store';

const props = defineProps<{ filter: Filter }>();
const library = useLibrary();
const peopleIndex = computed(() => pickerIndex(peopleOptions(library.people, library.groups)));
const publisherIndex = computed(() => pickerIndex(peopleOptions(library.people.filter(person => person.accounts.length), library.groups)));
function fallback(value: string) {
  const colon = value.indexOf(':'), platform = value.slice(0, colon), account = value.slice(colon + 1);
  return platform === 'person' ? library.people.find(person => person.id === Number(account))?.name ?? `人物 #${account}` : `${platformLabel(platform)} @${account}`;
}
const people = computed(() => peopleIndex.value.tagLabels(new Set(props.filter.people.map(id => `person:${id}`)), fallback));
const publishers = computed(() => publisherIndex.value.tagLabels(new Set(props.filter.publishers), fallback));
const entries = computed(() => {
  const filter = props.filter;
  const rows: [string, string][] = [];
  if (filter.people.length) {
    const modes = [filter.onlySelected ? '仅限所选' : '可含他人'];
    if (filter.people.length > 1) modes.unshift(filter.match === 'all' ? '全部同框' : '任一入镜');
    rows.push(['人物', `${people.value.join('、')}（${modes.join('，')}）`]);
  }
  if (filter.publishers.length) rows.push(['发布者', publishers.value.join('、')]);
  if (filter.start) rows.push(['开始时间', dateLabel(filter.start)]);
  if (filter.end) rows.push(['结束时间', `${dateLabel(filter.end)}（不含）`]);
  if (filter.include_no_faces) rows.push(['照片范围', '包含无人脸图片']);
  return rows;
});
const emptyLabel = '未设置筛选';
const shareText = computed(() => entries.value.map(([label, value]) => `${label}：${value}`).join('；') || emptyLabel);
defineExpose({ shareText });
watch(() => !!props.filter.people.length || props.filter.publishers.some(value => value.startsWith('person:')), needed => {
  if (needed) void library.load().catch(() => {});
}, { immediate: true });
</script>
<template>
  <section class="room-filters" aria-label="出题筛选"><h3>出题筛选</h3>
    <p v-if="!entries.length">{{ emptyLabel }}</p>
    <dl v-else>
      <template v-for="[label, value] in entries" :key="label"><dt>{{ label }}</dt><dd>{{ value }}</dd></template>
    </dl>
  </section>
</template>
<style scoped>
.room-filters h3 { margin: 0 0 6px; font-size: 1em; }
.room-filters dl { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 4px 12px; margin: 0; }
.room-filters dt, .room-filters p { color: var(--muted); }
.room-filters dd, .room-filters p { margin: 0; overflow-wrap: anywhere; }
</style>
