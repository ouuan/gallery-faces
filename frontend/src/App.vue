<script setup lang="ts">
import { ja } from "./shared/locale";
import { onMounted, watchEffect } from "vue";
import {
  NConfigProvider,
  zhCN, jaJP, dateJaJP,
  dateZhCN,
  NMessageProvider,
  NNotificationProvider,
  NDialogProvider,
  darkTheme,
} from "naive-ui";
import { Code2, Images, Rss, Settings } from "@lucide/vue";
import { feedHref, filterOnlyQuery, fromQuery } from './filters/filters';
import ThemePicker from './app/ThemePicker.vue';
import SiteAnnouncements from './app/SiteAnnouncements.vue';
import NavigationMenu from './app/NavigationMenu.vue';
import GalleryLinks from './app/GalleryLinks.vue';
import { currentPageTitle } from './shared/page-title';
import { useLibrary } from "./shared/store";
import { themeColors } from "./app/theme-colors";
const store = useLibrary();
onMounted(() => {
  void store.loadSite().catch(() => {});
});
watchEffect(
  () =>
    (document.documentElement.dataset.theme = store.dark ? "dark" : "light"),
);
</script>
<template>
  <n-config-provider class="site-layout flex min-h-dvh flex-col" :locale="ja ? jaJP : zhCN" :date-locale="ja ? dateJaJP : dateZhCN"
    :theme="store.dark ? darkTheme : null"
    :theme-overrides="{
      common: {
        ...themeColors(store.dark),
        borderRadius: '6px',
        fontFamily: 'system-ui, -apple-system, sans-serif',
      },
      Button: { heightMedium: '44px' },
      Input: { heightMedium: '44px' },
      Select: { peers: { InternalSelection: { heightMedium: '44px' } } },
      Cascader: { peers: { InternalSelection: { heightMedium: '44px' } } },
    }"
    ><n-message-provider
      ><n-dialog-provider>
        <n-notification-provider v-if="!ja" container-class="site-announcements" :scrollable="false">
          <SiteAnnouncements />
        </n-notification-provider>
        <header class="site-header">
          <div v-if="!ja" id="site-header-action"></div>
          <router-link class="brand" :to="ja || $route.path.startsWith('/admin') ? '/' : { path: '/', query: filterOnlyQuery(fromQuery($route.query)) }" :title="store.siteTitle" :aria-label="store.siteTitle"
            ><Images :size="23" aria-hidden="true" /><span class="truncate">{{
              store.siteTitle
            }}</span></router-link
          >
          <NavigationMenu v-if="!ja && !$route.path.startsWith('/admin')" v-slot="{ drawer, close }"
            :title="$route.path === '/' ? store.siteTitle : currentPageTitle" menu="图库菜单" drawer-title="图库菜单">
            <GalleryLinks :drawer="drawer" @navigate="close" />
          </NavigationMenu>
          <div class="header-actions">
            <a v-if="!ja && !$route.path.startsWith('/admin')" class="icon-link" :href="feedHref(fromQuery($route.query))" title="订阅图库 RSS" aria-label="订阅图库 RSS"><Rss :size="18" aria-hidden="true" /></a>
            <ThemePicker />
            <router-link v-if="!ja" to="/admin/import" class="nav-link" aria-label="管理"
              ><Settings :size="18" /><span>管理</span></router-link
            >
          </div>
        </header>
        <router-view />
        <footer v-if="!ja" class="site-footer mt-auto flex flex-wrap items-center justify-center gap-2 border-t border-line px-4 py-2.5 text-[13px] text-muted">
          <a href="https://github.com/ouuan/gallery-faces" target="_blank" rel="noopener noreferrer">
            <Code2 :size="16" aria-hidden="true" />源代码
          </a>
          <span aria-hidden="true">·</span>
          <span class="inline-flex items-center gap-1.5">Made by <a href="https://ouuan.moe/about" target="_blank" rel="noopener noreferrer">ouuan</a></span>
        </footer>
      </n-dialog-provider></n-message-provider
  ></n-config-provider>
</template>

<style scoped>
.site-footer a { @apply inline-flex min-h-11 items-center gap-1.5 text-inherit hover:text-accent; }
.site-layout {
  --site-header-height: 64px;
}
.site-header {
  flex-shrink: 0;
  gap: 16px;
  height: var(--site-header-height);
  border-bottom: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 28px;
  background: var(--panel);
  position: sticky;
  top: 0;
  z-index: 10;
}
.brand {
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 18px;
  font-weight: 650;
  color: var(--text);
}
.site-header > :deep(.gallery-nav) {
  margin-inline-end: auto;
}
.header-actions {
  flex-shrink: 0;
}
.header-actions,
.nav-link {
  @apply flex items-center gap-4;
}
.header-actions:has(> .icon-link) { gap: 4px; }
@screen md {
  .header-actions:has(> .icon-link) > .nav-link { padding-inline-start: calc((44px - 18px) / 2); }
}
.header-actions > .icon-link { color: var(--text); }
.header-actions > .icon-link:hover { background: var(--bg); }
.nav-link {
  @apply gap-2 min-h-11 text-ink;
}
#site-header-action { min-width: 0; }
#site-header-action:empty { display: none; }
.site-header:has(.drawer-trigger) .brand,
.site-header:has(.drawer-trigger) .nav-link { display: none; }
@screen lt-sm {
  .site-header {
    padding: 0 16px;
  }
  .brand {
    font-size: 16px;
  }
  .brand svg {
    width: 20px;
  }
  .header-actions {
    gap: 10px;
  }
  .nav-link {
    @apply min-w-11 justify-center;
  }
  .nav-link span {
    display: none;
  }
}
.site-layout:has(> .duplicates-shell) { height: 100dvh; }
@media (max-height: 500px) and (orientation: landscape) {
  .site-layout:has(> .duplicates-shell) { --site-header-height: 48px; }
  .duplicates-shell + .site-footer { padding-block: 0; }
}
</style>
