import { mount } from '@vue/test-utils';
import { expect, it } from 'vitest';
import TaskTable, { type TaskRecord } from '../src/admin/TaskTable.vue';

const download: TaskRecord = { id: 1, kind: 'download', subtype: 'download', tier: '', status: 'done', stage: '',
  download_accounts: [], done: 0, total: 0, speed: 0, payload: {}, result: {} };

it.each([
  ['done', '完成时间', true, true, '2026/11/18 00:00:00 至 2026/11/19 00:00:00（不含）'],
  ['failed', '失败时间', true, false, '自 2026/11/18 00:00:00 起'],
  ['cancelled', '取消时间', false, true, '截至 2026/11/19 00:00:00（不含）'],
] as const)('shows the %s timestamp and recorded download bounds', async (status, label, hasStart, hasEnd, range) => {
  const task = { ...download, status, elapsed_seconds: 389,
    created_at: new Date(2026, 10, 18, 9, 2).toISOString(), finished_at: new Date(2026, 10, 18, 10, 3).toISOString(),
    payload: { start: hasStart ? new Date(2026, 10, 18).toISOString() : undefined, end: hasEnd ? new Date(2026, 10, 19).toISOString() : undefined },
    result: { imported: 3, skipped_existing: 2, skipped_trashed: 1 } };
  const table = mount(TaskTable, { props: { tasks: [task], loading: false } });
  expect(table.text()).toContain('新入库 3 张 · 跳过 3 张');
  expect(table.text()).toContain('已运行 6 分 29 秒');
  await table.get('.disclosure').trigger('click');
  const detail = table.get('.detail').text();
  expect(detail).toContain(`${label}：2026/11/18 10:03`);
  expect(detail).toContain('创建时间：2026/11/18 09:02');
  expect(detail).toContain(`下载范围：${range}`);
  table.unmount();
});

it('shows the recognition network identifier only in expanded details', async () => {
  const task = { ...download, kind: 'recognition', subtype: 'recognition', payload: { network: 'test-network' } };
  const table = mount(TaskTable, { props: { tasks: [task], loading: false } });
  const disclosure = table.get('.disclosure');
  expect(table.html()).not.toContain('test-network');
  await disclosure.trigger('click');
  expect(table.get('.detail').text()).toContain('网络标识：test-network');
  await disclosure.trigger('click');
  expect(table.html()).not.toContain('test-network');
  table.unmount();
});

it('shows the retry count on the original row and the latest task IDs in its details', async () => {
  const task = { ...download, status: 'failed', retry_info: { count: 2, task_ids: [12, 13] } };
  const table = mount(TaskTable, { props: { tasks: [task], loading: false } });
  expect(table.get('.state').text()).toContain('失败');
  expect(table.get('.state').text()).toContain('已重试 2 次');
  await table.get('.disclosure').trigger('click');
  expect(table.get('.detail').text()).toContain('最近重试任务：#12、#13');
  table.unmount();
});

it('distinguishes this round from cumulative runtime after resuming a download', async () => {
  const task = { ...download, status: 'running', rounds: 4, round_seconds: 121, elapsed_seconds: 389,
    started_at: new Date(2026, 10, 18, 9, 5).toISOString(), round_started_at: new Date(2026, 10, 18, 9, 42).toISOString() };
  const table = mount(TaskTable, { props: { tasks: [task], loading: false } });
  expect(table.text()).toContain('本轮 2 分 1 秒');
  expect(table.text()).toContain('累计 6 分 29 秒');
  await table.get('.disclosure').trigger('click');
  expect(table.text()).toContain('任务开始：2026/11/18 09:05:00');
  expect(table.text()).toContain('第 4 轮开始：2026/11/18 09:42:00');
  table.unmount();
});

it('expands the selected task with its own publisher and recorded scope', async () => {
  const base = { kind: 'avatar', subtype: 'avatar', tier: '', status: 'done', stage: '',
    download_accounts: [], done: 0, total: 0, speed: 0, result: {} };
  const tasks: TaskRecord[] = [
    { ...base, id: 1, payload: { platform: 'x', username: 'example' } },
    { ...base, id: 2, payload: { platform: 'instagram', username: 'example' } },
    { ...base, id: 3, kind: 'download', subtype: 'download', payload: { scope: { retweets: false } } },
  ];
  const table = mount(TaskTable, { props: { tasks, loading: false } });
  for (const [index, label] of ['发布者账号：X @example', '发布者账号：Instagram @example', '抓取范围：不含转推'].entries()) {
    const row = table.findAll('tbody')[index]!;
    await row.get('.disclosure').trigger('click');
    expect(row.get('.detail').text()).toContain(label);
    expect(table.findAll('.detail')).toHaveLength(1);
  }
  table.unmount();
});
