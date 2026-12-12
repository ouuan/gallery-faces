<script setup lang="ts">
import { h, onMounted } from 'vue';
import { NButton, useNotification } from 'naive-ui';
import { api, dateLabel } from '../api/api';
import type { components } from '../api/schema';

const notifications = useNotification();

onMounted(async () => {
  const items = await api<components['schemas']['Announcement'][]>('/announcements').catch(() => []);
  if (!Array.isArray(items)) return;
  const queue = items.values();
  function showNext() {
    for (const item of queue) {
      const key = `gallery-faces:announcement:${item.id}:read`;
      try { if (localStorage.getItem(key) === '1') continue; } catch {}
      const notice = notifications.create({
        title: item.title,
        content: item.content,
        meta: () => h('time', { datetime: item.published_at }, `发布时间：${dateLabel(item.published_at)}`),
        closable: false,
        action: () => h(NButton, { onClick() {
          try { localStorage.setItem(key, '1'); } catch {}
          notice.destroy();
        } }, () => '已读'),
        onAfterLeave: showNext,
      });
      break;
    }
  }
  showNext();
});
</script>

<template></template>

<style>
.site-announcements .n-notification-main { max-height: calc(100dvh - 48px); overflow-wrap: anywhere; }
.site-announcements .n-notification-main__header { overflow: auto; max-height: 25dvh; flex-shrink: 0; }
.site-announcements .n-notification-main__content { @apply overflow-auto overscroll-contain; }
.site-announcements .n-notification-main-footer { @apply shrink-0 gap-2; }
</style>
