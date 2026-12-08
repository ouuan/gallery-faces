<script setup lang="ts">
import { ref, useId } from 'vue';
import { UserRound } from '@lucide/vue';
import { NButton, NInput } from 'naive-ui';

const nickname = defineModel<string>({ required: true });
const props = defineProps<{ confirmName?: (name: string) => Promise<boolean> }>();
const titleId = useId();
const dialog = ref<HTMLDialogElement | null>(null);
const draft = ref('');
const saving = ref(false);

function edit() {
  draft.value = nickname.value;
  dialog.value?.showModal();
}

async function save() {
  const name = draft.value.trim();
  if (!name || saving.value) return;
  saving.value = true;
  try {
    if (props.confirmName && !await props.confirmName(name)) return;
    nickname.value = name;
    dialog.value?.close();
  } finally { saving.value = false; }
}
</script>

<template>
  <button type="button" class="nickname-trigger" aria-haspopup="dialog" :aria-label="`修改昵称，${nickname}`" @click="edit">
    <UserRound :size="17" aria-hidden="true" /><span>{{ nickname }}</span>
  </button>
  <dialog ref="dialog" class="nickname-dialog" :aria-labelledby="titleId" :closedby="saving ? 'none' : 'any'" @cancel="saving && $event.preventDefault()">
    <form @submit.prevent="save">
      <h2 :id="titleId">修改昵称</h2>
      <label>昵称<n-input v-model:value="draft" clearable :disabled="saving" :maxlength="24" :input-props="{ 'aria-label': '昵称', autocomplete: 'nickname', autofocus: true }" /></label>
      <div><n-button :disabled="saving" @click="dialog?.close()">取消</n-button><n-button type="primary" attr-type="submit" :disabled="!draft.trim()" :loading="saving">保存</n-button></div>
    </form>
  </dialog>
</template>

<style scoped>
.nickname-trigger { display: inline-flex; align-items: center; gap: 7px; max-width: 48%; min-height: 44px; padding-inline: 12px; margin-inline-start: auto; border: 1px solid var(--line); border-radius: 10px; background: var(--panel); color: var(--text); }
.nickname-trigger svg { flex: none; color: var(--accent); }
.nickname-trigger span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.nickname-dialog { width: min(22rem, calc(100% - 32px)); box-sizing: border-box; margin: auto; padding: 22px; border: 1px solid var(--line); border-radius: 12px; background: var(--panel); color: var(--text); }
.nickname-dialog::backdrop { background: rgb(0 0 0 / .4); }
form, label { display: grid; gap: 8px; }
form { gap: 20px; }
h2 { margin: 0; font-size: 1.25rem; }
form > div { display: flex; justify-content: flex-end; gap: 8px; }
</style>
