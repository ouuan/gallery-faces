<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { NButton, NCheckbox, NInput, NModal, NPopconfirm, NSelect, useMessage } from 'naive-ui';
import { api, dateLabel, platformLabel } from './api';
import type { components } from './schema';
import CookieGuide from './CookieGuide.vue';

type Account = components['schemas']['DownloadAccount'];
type Proxy = components['schemas']['Proxy'];
type Row = Account | Proxy;
const tabs = [{ key: 'x', label: 'X' }, { key: 'instagram', label: 'Instagram' }, { key: 'proxies', label: '代理管理' }];
const route = useRoute(), router = useRouter(), message = useMessage();
const tab = computed(() => tabs.find(item => item.key === route.query.tab)?.key || 'x');
const isProxy = computed(() => tab.value === 'proxies');
const kind = computed(() => isProxy.value ? 'proxies' : 'accounts');
const subject = computed(() => isProxy.value ? '代理' : '账号');
const accounts = ref<Account[]>([]), proxies = ref<Proxy[]>([]);
const rows = computed<Row[]>(() => isProxy.value ? proxies.value : accounts.value.filter(row => row.platform === tab.value));
const proxyOptions = computed(() => [{ value: 0, label: '继承部署环境' }, ...proxies.value.map(row => ({ value: row.id, label: `${row.alias} · ${row.hint}` }))]);
const formOpen = ref(false), editing = ref<Row>(), alias = ref(''), proxyId = ref(0), enabled = ref(true);
const mode = ref<'file' | 'text'>('file'), text = ref(''), url = ref(''), file = ref<File>();
const busy = ref(false), loaded = ref(false), error = ref(''), formError = ref('');
const pending = (row: Row) => row.test_status === 'queued' || row.test_status === 'running';
let timer: ReturnType<typeof setTimeout>, sequence = 0;
async function load() {
  const request = ++sequence;
  clearTimeout(timer);
  try {
    const [nextAccounts, nextProxies] = await Promise.all([api<Account[]>('/admin/accounts'), api<Proxy[]>('/admin/proxies')]);
    if (request !== sequence) return;
    accounts.value = nextAccounts;
    proxies.value = nextProxies;
    loaded.value = true;
    error.value = '';
    if ([...nextAccounts, ...nextProxies].some(pending)) timer = setTimeout(load, 2000);
  } catch (failure) {
    if (request === sequence) error.value = (failure as Error).message;
  }
}
onMounted(load);
onUnmounted(() => { sequence++; clearTimeout(timer); });
function openForm(row?: Row) {
  editing.value = row;
  alias.value = row?.alias || '';
  proxyId.value = row && 'proxy_id' in row ? row.proxy_id || 0 : 0;
  enabled.value = row && 'enabled' in row ? row.enabled : true;
  mode.value = 'file';
  formError.value = '';
  formOpen.value = true;
}
watch(formOpen, open => { if (!open) { text.value = ''; url.value = ''; file.value = undefined; } });
watch(tab, () => { formOpen.value = false; });
watch(mode, () => { file.value = undefined; text.value = ''; });
async function save() {
  busy.value = true;
  formError.value = '';
  const body = new FormData();
  body.set('alias', alias.value.trim());
  if (isProxy.value) {
    if (url.value) body.set('url', url.value.trim());
  } else {
    body.set('platform', tab.value);
    body.set('enabled', String(enabled.value));
    if (proxyId.value) body.set('proxy_id', String(proxyId.value));
    if (mode.value === 'file' && file.value) body.set('file', file.value);
    if (mode.value === 'text' && text.value) body.set('text', text.value);
  }
  try {
    const row = editing.value;
    await api(`/admin/${kind.value}${row ? `/${row.id}` : ''}`, { method: row ? 'PUT' : 'POST', body });
    formOpen.value = false;
    message.success('已保存');
    await load();
  } catch (failure) { formError.value = (failure as Error).message; }
  finally { busy.value = false; }
}
async function act(row: Row, test: boolean) {
  busy.value = true;
  try {
    await api(`/admin/credentials/${kind.value}/${row.id}${test ? '/test' : ''}`, { method: test ? 'POST' : 'DELETE' });
    await load();
  } catch (failure) { message.error((failure as Error).message); }
  finally { busy.value = false; }
}
</script>

<template>
  <div class="accounts-panel"><nav class="account-tabs" aria-label="账号与代理">
    <router-link v-for="item in tabs" :key="item.key" :to="{ query: { tab: item.key } }" :aria-current="tab === item.key ? 'page' : undefined">{{ item.label }}</router-link>
  </nav>
  <div class="account-toolbar">
    <p class="hint">{{ isProxy ? '代理可供两个平台的账号共用' : '新任务按顺序使用已启用的账号' }}</p>
    <n-button type="primary" @click="openForm()">添加{{ subject }}</n-button>
  </div>
  <p v-if="error" role="alert">{{ error }} <n-button @click="load">重新加载</n-button></p>
  <p v-else-if="!loaded" role="status">正在加载…</p>
  <p v-else-if="!rows.length" class="hint">{{ isProxy ? '尚未添加代理' : `尚未添加 ${platformLabel(tab)} 账号` }}</p>
  <article v-for="row in rows" :key="kind + row.id" class="account-row">
    <div>
      <h3>{{ row.alias }} <small>{{ row.hint || '身份待验证' }}</small></h3>
      <p v-if="'enabled' in row">{{ row.enabled ? '已启用' : '已停用' }} · {{ proxyOptions.find(option => option.value === (row.proxy_id || 0))?.label }}</p>
      <p v-else>{{ row.references_count }} 个账号使用</p>
      <div role="status" class="test-status">
        <span v-if="pending(row)">{{ row.test_status === 'queued' ? '等待测试' : '正在测试…' }}</span>
        <span v-else-if="row.test_status === 'failed' || row.test_status === 'cancelled'">{{ row.test_status === 'failed' ? '测试失败' : '测试已取消' }}</span>
        <span v-else-if="!row.tested_at">待重新测试</span>
        <template v-if="row.tested_at">
          <span v-for="(result, platform) in row.test_result" :key="platform">{{ platformLabel(platform) }} · {{ result.message }}（{{ result.milliseconds }} ms）</span>
          <span>上次测试 {{ dateLabel(new Date(row.tested_at * 1000).toISOString()) }}</span>
        </template>
      </div>
    </div>
    <div class="row-actions">
      <n-button :disabled="busy || pending(row)" @click="act(row, true)">测试{{ subject }}</n-button>
      <n-button :disabled="busy" @click="openForm(row)">编辑</n-button>
      <n-popconfirm @positive-click="act(row, false)"><template #trigger><n-button :disabled="busy">删除</n-button></template>删除「{{ row.alias }}」？</n-popconfirm>
    </div>
  </article>
  </div>
  <n-modal v-model:show="formOpen" preset="card" class="credential-dialog" :title="`${editing ? '编辑' : '添加'}${subject}`" :aria-label="`${editing ? '编辑' : '添加'}${subject}`" :mask-closable="!busy" :closable="!busy" :close-on-esc="!busy" :content-style="{ overflowY: 'auto', minHeight: 0 }">
    <form id="credential-editor" class="credential-form" @submit.prevent="save" autocomplete="off">
      <label class="field-label">别名<n-input v-model:value="alias" :maxlength="80" placeholder="输入便于识别的名称" /></label>
      <template v-if="isProxy">
        <label class="field-label">代理地址<n-input v-model:value="url" type="password" :input-props="{ autocomplete: 'new-password' }" :placeholder="editing ? '留空保留原地址和认证信息' : 'socks5h://user:password@host:port'" /></label>
        <p class="hint">支持 HTTP、HTTPS、SOCKS5 和 SOCKS5h。替换时填写完整连接信息</p>
      </template>
      <template v-else>
        <label class="field-label">使用代理<n-select v-model:value="proxyId" :options="proxyOptions" /></label>
        <n-checkbox v-model:checked="enabled">启用账号</n-checkbox>
        <fieldset><legend>{{ editing ? '替换 Cookie（可选）' : 'Cookie' }}</legend>
          <div class="cookie-controls"><label><input v-model="mode" type="radio" value="file">上传文件</label><label><input v-model="mode" type="radio" value="text">粘贴内容</label><CookieGuide /></div>
          <input v-if="mode === 'file'" type="file" accept=".txt" aria-label="Netscape Cookie 文件" @change="file = ($event.target as HTMLInputElement).files?.[0]">
          <n-input v-else v-model:value="text" type="textarea" placeholder="粘贴 Cookie 请求头或 JSON 数组" :input-props="{ spellcheck: false, 'aria-label': 'Cookie 内容' }" />
          <p class="hint">仅保存当前平台的 Cookie，最大 1 MiB</p>
        </fieldset>
      </template>
      <p v-if="formError" role="alert" class="error-text">{{ formError }}</p>
    </form>
    <template #footer><div class="form-actions"><n-button :disabled="busy" @click="formOpen = false">取消</n-button><n-button type="primary" attr-type="submit" form="credential-editor" :loading="busy" :disabled="busy || !alias.trim() || (!editing && !(isProxy ? url.trim() : mode === 'file' ? file : text.trim()))">保存</n-button></div></template>
  </n-modal>
</template>

<style scoped>
.account-tabs, .row-actions, .account-toolbar, .cookie-controls, .form-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.accounts-panel { container-type: inline-size; max-width: 64rem; }
.account-tabs { border-bottom: 1px solid var(--line); gap: 4px; }
.account-tabs a { display: inline-flex; align-items: center; justify-content: center; min-height: 44px; min-width: 44px; padding-inline: 12px; border-bottom: 2px solid transparent; color: var(--muted); text-decoration: none; }
.account-tabs a[aria-current] { color: var(--accent); border-color: currentColor; }
.account-toolbar { justify-content: space-between; margin-block: 16px 4px; }
.account-toolbar .hint { margin: 0; }
.account-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 16px; border-bottom: 1px solid var(--line); padding-block: 16px; overflow-wrap: anywhere; }
@container (max-width: 32rem) { .account-row { grid-template-columns: minmax(0, 1fr); gap: 8px; } }
.account-row h3, .account-row p { margin: 0 0 4px; }
.account-row small, .test-status { color: var(--muted); font-weight: 400; }
.test-status { display: grid; font-size: 13px; }
:global(.credential-dialog.n-card) { width: min(520px, calc(100vw - 32px)); max-height: 90dvh; }
.credential-form { display: grid; gap: 16px; }
.credential-form .field-label, .credential-form p { margin: 0; }
.credential-form fieldset { min-width: 0; margin: 0; border: 1px solid var(--line); border-radius: 6px; padding: 12px; }
.credential-form input[type=file] { max-width: 100%; }
.cookie-controls { gap: 4px 12px; margin-bottom: 4px; }
.cookie-controls label, .cookie-controls :deep(button) { display: inline-flex; align-items: center; min-height: 44px; }
.form-actions { justify-content: flex-end; }
</style>
