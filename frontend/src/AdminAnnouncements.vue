<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { NAlert, NButton, NInput, useMessage } from 'naive-ui';
import { api, ApiError, dateLabel, send } from './api';
import { useConfirm } from './confirm';
import type { components } from './schema';

type Item = components['schemas']['AdminAnnouncement'];
const path = '/admin/announcements';
const confirm = useConfirm(), message = useMessage();
const items = ref<Item[]>([]), loading = ref(true), busy = ref(false), error = ref('');
const editing = ref<number | null>(null), title = ref(''), content = ref('');
const titleInput = ref<InstanceType<typeof NInput> | null>(null);
const lists = computed(() => [
  { label: '发布中', items: items.value.filter(item => !item.archived_at) },
  { label: '已归档', items: items.value.filter(item => item.archived_at) },
]);

async function load() {
  loading.value = true;
  error.value = '';
  try { items.value = await api<Item[]>(path); }
  catch (cause) { error.value = (cause as Error).message; }
  finally { loading.value = false; }
}
function edit(item?: Item) {
  editing.value = item?.id ?? null;
  title.value = item?.title ?? '';
  content.value = item?.content ?? '';
  if (item) titleInput.value?.focus();
}
async function mutate(action: () => Promise<unknown>, success: string) {
  if (busy.value) return;
  busy.value = true;
  try {
    await action();
    message.success(success);
    await load();
  } catch (cause) {
    message.error((cause as Error).message);
    if (cause instanceof ApiError && cause.status === 409) await load();
  } finally { busy.value = false; }
}
function save() {
  if (!title.value.trim() || !content.value.trim()) return;
  const target = editing.value === null ? path : `${path}/${editing.value}/replace`;
  return mutate(async () => {
    await send(target, { title: title.value.trim(), content: content.value.trim() });
    edit();
  }, '通知已发布');
}
async function archive(item: Item) {
  if (!await confirm(`归档「${item.title}」？`)) return;
  await mutate(async () => {
    await api(`${path}/${item.id}/archive`, { method: 'POST' });
    if (item.id === editing.value) edit();
  }, '通知已归档');
}
onMounted(load);
</script>

<template>
  <form class="announcement-form" @submit.prevent="save">
    <h2>{{ editing === null ? '新通知' : '编辑通知' }}</h2>
    <label class="field-label">标题<n-input ref="titleInput" v-model:value="title" :input-props="{ 'aria-label': '标题' }" :disabled="busy" :maxlength="100" /></label>
    <label class="field-label">正文<n-input v-model:value="content" type="textarea" :input-props="{ 'aria-label': '正文' }" :disabled="busy" :maxlength="4000" :autosize="{ minRows: 3, maxRows: 8 }" /></label>
    <div class="announcement-actions">
      <n-button type="primary" attr-type="submit" :disabled="busy || !title.trim() || !content.trim()">{{ editing === null ? '发布通知' : '发布新版本' }}</n-button>
      <n-button v-if="editing !== null" :disabled="busy" @click="edit()">取消编辑</n-button>
    </div>
  </form>
  <p v-if="loading" class="muted" role="status">正在加载通知…</p>
  <n-alert v-else-if="error" type="error">{{ error }} <n-button text @click="load">重试</n-button></n-alert>
  <template v-else>
    <section v-for="list in lists" :key="list.label" :aria-label="list.label" class="announcement-list">
      <h2>{{ list.label }}</h2>
      <p v-if="!list.items.length" class="muted">暂无{{ list.label }}通知</p>
      <article v-for="item in list.items" :key="item.id">
        <h3>{{ item.title }}</h3>
        <p class="announcement-content">{{ item.content }}</p>
        <div class="announcement-times muted">
          <time :datetime="item.published_at">发布时间：{{ dateLabel(item.published_at) }}</time>
          <time v-if="item.archived_at" :datetime="item.archived_at">归档时间：{{ dateLabel(item.archived_at) }}</time>
        </div>
        <div v-if="!item.archived_at" class="announcement-actions">
          <n-button :disabled="busy" @click="edit(item)">编辑</n-button>
          <n-button :disabled="busy" @click="archive(item)">归档</n-button>
        </div>
      </article>
    </section>
  </template>
</template>

<style scoped>
.announcement-form, .announcement-list { max-width: 72ch; }
.announcement-list { margin-top: 28px; }
.announcement-list article { padding-block: 12px; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
.announcement-list h3 { margin: 0; }
.announcement-content { white-space: pre-wrap; margin-block: 6px; }
.announcement-actions, .announcement-times { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; }
.announcement-times { font-variant-numeric: tabular-nums; }
.announcement-times + .announcement-actions { margin-top: 8px; }
</style>
