import type { components } from '../../api/schema';
import type TaskConflicts from './TaskConflicts.vue';

type Row = components['schemas']['BatchResult'] | components['schemas']['ImportResult'];
type Resolution = components['schemas']['Resolution'];

// Keep successful and skipped rows in their original positions across rounds of confirmation.
export async function resolveBatch<T extends Row>(
  dialog: InstanceType<typeof TaskConflicts>, rows: T[],
  submit: (selected: T[], resolutions: Record<string, Resolution>) => Promise<T[]>,
) {
  let pending = rows.flatMap((row, i) => row.conflict ? [i] : []);
  let changed = false;
  while (pending.length) {
    const choices = await dialog.choose(pending.map(index => rows[index]!.conflict!), changed);
    const resolutions: Record<string, Resolution> = {};
    const selected = pending.filter((index, i) => {
      const row = rows[index]!;
      const choice = choices[i];
      if (!choice) return false;
      resolutions['id' in row ? row.id : row.value] = choice;
      return true;
    });
    if (!selected.length) return;
    const updates = await submit(selected.map(index => rows[index]!), resolutions);
    updates.forEach((row, i) => { rows[selected[i]!] = row; });
    pending = selected.filter(index => rows[index]!.conflict);
    changed = true;
  }
}
