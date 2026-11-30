<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { NButton } from "naive-ui";
import { Download, RefreshCw } from "@lucide/vue";
import { useConfirm } from './confirm';
import { taskStatusLabels } from './TaskTable.vue';
import { api, dateLabel, restoreSourceLabel } from "./api";
import type { components } from "./schema";

const status = ref<components["schemas"]["CacheStatus"] | null>(null);
const loading = ref(false);
const submitting = ref(false);
const confirm = useConfirm();
const restoreError = ref('');
const unavailable = computed(() => {
  const data = status.value;
  if (data?.restore && ['queued', 'running'].includes(data.restore.status)) return '已有恢复任务';
  if (data?.config?.low_bytes == null) return '尚未配置低水位';
  const free = data.volumes.find(volume => volume.folders.includes('originals'))?.free_bytes;
  if (free == null) return '无法读取原图盘可用空间';
  if (free <= data.config.low_bytes) return '原图盘已达到低水位';
  const originals = data.inventory.find(item => item.folder === 'originals');
  if (originals && !originals.evicted && !originals.lost && !originals.missing && !originals.unknown) return '没有需要恢复的原图';
  return '';
});

async function restoreOriginals() {
  if (!status.value || unavailable.value || submitting.value || !await confirm('尝试从导入副本或来源帖恢复所有缺失原图？已标记丢失的原图也会重试，达到原图盘低水位时停止。')) return;
  submitting.value = true;
  restoreError.value = '';
  try { status.value.restore = await api('/admin/media-cache/restore-originals', { method: 'POST' }); }
  catch (cause) { restoreError.value = (cause as Error).message; }
  finally { submitting.value = false; }
}
const error = ref("");
const number = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const percent = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 });
const hitRate = (hits: number, misses: number) => hits + misses ? percent.format(hits / (hits + misses)) : "暂无读取";
const size = (bytes: number | null) => bytes === null ? "未知" : `${number.format(bytes / 2 ** 30)} GiB`;
const date = (seconds: number) => dateLabel(new Date(seconds * 1000).toISOString());
const label = (folder: string) => folder === "images" ? "展示图" : "原图";
const outcome = { target: "已达到目标", exhausted: "无更多可淘汰文件", error: "清理中断" };

async function refresh() {
  if (loading.value) return;
  loading.value = true;
  error.value = "";
  try { status.value = await api("/admin/media-cache"); }
  catch (cause) { error.value = (cause as Error).message; }
  finally { loading.value = false; }
}
onMounted(refresh);
</script>

<template>
  <section class="cache" aria-labelledby="cache-heading">
    <header><h2 id="cache-heading">图片磁盘缓存</h2>
      <n-button size="small" :loading="loading" :disabled="loading" @click="refresh">
        <template #icon><RefreshCw :size="15" /></template>刷新状态
      </n-button>
    </header>
    <p v-if="error" role="alert">缓存状态加载失败：{{ error }}</p>
    <p v-if="loading && !status" class="hint" role="status">正在读取缓存状态…</p>
    <template v-if="status">
      <p v-if="!status.config">尚未收到 worker 的缓存配置</p>
      <p v-else-if="status.config.low_bytes === null">自动清理未启用</p>
      <p v-else>自动清理已启用：每块盘低于 <strong>{{ size(status.config.low_bytes) }}</strong> 时开始，清至 <strong>{{ size(status.config.target_bytes) }}</strong> 可用空间</p>
      <p v-if="status.config">近期使用保护：<strong>{{ status.config.min_idle_seconds == null ? '未上报' : status.config.min_idle_seconds === 0 ? '已关闭（0 小时）' : `${status.config.min_idle_seconds / 3600} 小时` }}</strong></p>
      <table><caption>源站缓存读取（最近 24 小时）</caption>
        <thead><tr><th scope="col">类型</th><th scope="col">命中率</th><th scope="col">命中</th><th scope="col">未命中</th><th scope="col">成功恢复</th></tr></thead>
        <tbody><tr v-for="item in status.activity_24h" :key="item.folder"><th scope="row">{{ label(item.folder) }}</th><td>{{ hitRate(item.hits, item.misses) }}</td><td>{{ number.format(item.hits) }}</td><td>{{ number.format(item.misses) }}</td><td>{{ number.format(item.recoveries) }}</td></tr></tbody>
      </table>
      <table><caption>当前文件数（不含回收站）</caption>
        <thead><tr><th scope="col">类型</th><th scope="col">在盘</th><th scope="col">已淘汰</th><th scope="col">已丢失</th><th scope="col">缺失</th><th v-if="status.inventory?.some(item => item.unknown)" scope="col">未核实</th></tr></thead>
        <tbody><tr v-for="item in status.inventory" :key="item.folder"><th scope="row">{{ label(item.folder) }}</th><td>{{ number.format(item.present) }}</td><td>{{ number.format(item.evicted) }}</td><td>{{ item.folder === 'originals' ? number.format(item.lost) : '—' }}</td><td>{{ number.format(item.missing) }}</td><td v-if="status.inventory.some(row => row.unknown)">{{ number.format(item.unknown) }}</td></tr></tbody>
      </table>
      <div class="restore-action">
        <n-button size="small" :loading="submitting" :disabled="!!unavailable || loading || submitting" @click="restoreOriginals">
          <template #icon><Download :size="15" /></template>尝试恢复所有原图
        </n-button>
        <span v-if="unavailable" class="hint">{{ unavailable }}</span>
      </div>
      <p v-if="restoreError" role="alert">{{ restoreError }}</p>
      <p v-if="status.restore" class="hint" role="status">全库恢复 · {{ taskStatusLabels[status.restore.status] }} · 已恢复 {{ status.restore.restored }} 张，失败 {{ status.restore.failed }} 张，空间不足跳过 {{ status.restore.space_skipped }} 张<span v-if="status.restore.low_water"> · 原图盘已达到低水位</span><span v-if="status.restore.error"> · {{ status.restore.error }}</span></p>
      <ul v-if="status.restore?.sources?.length" aria-label="各来源恢复进度">
        <li v-for="item in status.restore.sources" :key="item.id">{{ restoreSourceLabel(item.source) }} #{{ item.id }} · {{ item.status === 'queued' && item.stage !== '等待处理' ? item.stage : taskStatusLabels[item.status] }} · 已恢复 {{ item.restored }} 张</li>
      </ul>
      <div v-for="volume in status.volumes" :key="volume.folders.join('/')" class="volume">
        <div class="volume-heading"><h3>{{ volume.folders.join(' · ') }}</h3><span>可用 {{ size(volume.free_bytes) }}</span></div>
        <template v-if="volume.last_cleanup">
          <p>上次清理：{{ date(volume.last_cleanup.finished_at) }} · {{ outcome[volume.last_cleanup.outcome] }}</p>
          <p class="hint">可用空间：{{ size(volume.last_cleanup.before_bytes) }} → {{ size(volume.last_cleanup.after_bytes) }}，当次目标 {{ size(volume.last_cleanup.target_bytes) }}</p>
          <table v-if="Object.keys(volume.last_cleanup.removals).length" aria-label="上次清理的实际淘汰阈值">
            <thead><tr><th scope="col">类型</th><th scope="col">淘汰张数</th><th scope="col">最短闲置</th><th scope="col">最低分</th></tr></thead>
            <tbody><tr v-for="(item, folder) in volume.last_cleanup.removals" :key="folder"><th scope="row">{{ label(folder) }}</th><td>{{ number.format(item.count) }}</td><td>{{ item.min_idle_days === null ? '—' : `${number.format(item.min_idle_days)} 天` }}</td><td>{{ item.min_score === null ? '—' : number.format(item.min_score) }}</td></tr></tbody>
          </table>
        </template>
        <p v-else class="hint">暂无清理记录</p>
      </div>
      <details><summary>淘汰规则</summary>
        <p>超过闲置保护期的原图和展示图在同一块盘上一起排序。淘汰分 = 闲置天数 × 新帖系数 ÷ 恢复成本。先删高分文件，同分先删恢复成本低的。</p>
        <p>两种图的新帖系数相同：发布时为 0.5，30 天内逐渐升至 1。没有发布日期按 1 计算。</p>
        <p>本地复制的成本为 1，编码为 2，远端下载为 40。删掉原图后，如果展示图只能靠重新下载再编码来恢复，它的成本就从 2 升到 42。</p>
        <p>最短闲置和最低分分别取自当次实际删除的文件，不是固定阈值。只剩一份本地大图时也可能被清理；缩略图不会被清理。</p>
      </details>
    </template>
  </section>
</template>

<style scoped>
.cache { max-width: 46rem; margin-block: 32px; font-variant-numeric: tabular-nums; }
header, .volume-heading { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px 16px; }
h2, h3 { margin: 0; }
p { margin: 8px 0; }
table { border-collapse: collapse; width: 100%; margin-block: 12px; }
caption { text-align: start; font-weight: 600; margin-bottom: 4px; }
td, th { padding: 6px 4px; text-align: end; border-bottom: 1px solid var(--line); }
th:first-child { text-align: start; }
thead th { color: var(--muted); font-weight: 500; }
.volume { margin-top: 20px; }
.restore-action { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.volume-heading h3 { font-size: 1rem; }
details { margin-top: 16px; color: var(--muted); }
summary { cursor: pointer; }
</style>
