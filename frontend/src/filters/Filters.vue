<script setup lang="ts">
import { t, ja } from "../shared/locale";
import LocalDateTime from "../shared/LocalDateTime.vue";
import { computed } from "vue";
import {
  NCheckbox,
  NRadioGroup,
  NRadioButton,
} from "naive-ui";
import { useLibrary } from "../shared/store";
import { hasFilters, type Filter } from "./filters";
import DateRangeHint from "../shared/DateRangeHint.vue";
import PublisherSelect from "../publishers/PublisherSelect.vue";
import PeopleMultiSelect from "../people/PeopleMultiSelect.vue";
const props = defineProps<{ modelValue: Filter; hideNoFaces?: boolean; contained?: boolean; hideHeading?: boolean }>(),
  emit = defineEmits(["update:modelValue", "clear"]);
const store = useLibrary();
const personValues = computed(() =>
  props.modelValue.people.map((id) => `person:${id}`),
);
function selectPeople(values: string[]) {
  set("people", values.map((value) => Number(value.slice(7))));
}
function set(key: keyof Filter, value: any) {
  emit("update:modelValue", { ...props.modelValue, [key]: value });
}
</script>
<template>
  <div class="filters" :class="{ 'filters-ja': ja }">
    <div v-if="!hideHeading" class="section-heading">
      <h2>{{ t("筛选照片") }}</h2>
      <button
        type="button"
        v-if="hasFilters(modelValue)"
        class="text-button filter-clear"
        @click="emit('clear')"
      >{{ t("清空") }}</button>
    </div>
    <fieldset>
      <legend>{{ t("照片中的人物") }}</legend>
      <p v-if="!store.people.length" class="muted">{{ t("尚未添加人物") }}</p>
      <people-multi-select
        v-else
        class="people-cascader"
        :to="contained ? false : undefined"
        :aria-label="t('照片中的人物')"
        :people="store.people"
        :groups="store.groups"
        :model-value="personValues"
        :placeholder="t('选择分组或搜索人物')"
        @update:model-value="selectPeople"
      />
      <p v-if="modelValue.people.length" class="hint">
        {{ ja ? `${modelValue.people.length}人を選択中` : `已选 ${modelValue.people.length} 位人物` }}
      </p>
      <div v-if="modelValue.people.length" class="people-modes">
        <n-radio-group v-if="modelValue.people.length > 1" role="radiogroup"
          :aria-label="t('人物匹配方式')" :value="modelValue.match" @update:value="set('match', $event)">
          <n-radio-button value="any">{{ t("任一入镜") }}</n-radio-button>
          <n-radio-button value="all">{{ t("全部同框") }}</n-radio-button>
        </n-radio-group>
        <n-radio-group role="radiogroup" :aria-label="t('是否包含其他人物')"
          :value="modelValue.onlySelected" @update:value="set('onlySelected', $event)">
          <n-radio-button :value="true">{{ t("仅限所选") }}</n-radio-button>
          <n-radio-button :value="false">{{ t("可含他人") }}</n-radio-button>
        </n-radio-group>
      </div>
    </fieldset>
    <fieldset>
      <legend>{{ t("发布者") }}</legend>
      <PublisherSelect include-other :to="contained ? false : undefined" :model-value="modelValue.publishers" @update:model-value="set('publishers', $event)" />
      <p class="hint">{{ t("匹配所选人物的关联账号或其他发布者账号") }}</p>
    </fieldset>
    <fieldset class="date-bounds">
      <legend>{{ t("发布日期") }}</legend>
      <label class="field-label date-field"
        >{{ t("从") }}<LocalDateTime update-value-on-close :contained="contained" :aria-label="t('开始时间')" :model-value="modelValue.start" @update:model-value="set('start', $event)" /></label
      ><label class="field-label date-field"
        >{{ t("至") }}<LocalDateTime update-value-on-close :contained="contained" :aria-label="t('结束时间')" :model-value="modelValue.end" @update:model-value="set('end', $event)" /></label>
      <DateRangeHint :start="modelValue.start" :end="modelValue.end" />
    </fieldset>
    <n-checkbox
      v-if="!hideNoFaces"
      :checked="modelValue.include_no_faces"
      @update:checked="set('include_no_faces', $event)"
      >{{ t("包含无人脸图片") }}</n-checkbox
    >
  </div>
</template>
<style scoped>
.section-heading h2 { font-size: 16px; }
.filters {
  @apply flex flex-col gap-6;

  > .section-heading { @apply relative mb-0; }
  .filter-clear {
    position: absolute;
    right: 0;
    top: 50%;
    transform: translateY(-50%);
  }
  .date-field { margin: 0 0 12px; }
  .date-field:last-child { margin-bottom: 0; }
  fieldset { padding: 0; border: 0; margin: 0; min-width: 0; }
  legend { font-weight: 650; margin-bottom: 12px; }
}
.people-cascader + .hint {
  margin: 8px 0;
}
.field-label.date-field {
  display: grid;
  grid-template-columns: 1em minmax(0, 1fr);
  align-items: center;
}
.filters-ja {
  > .section-heading { @apply min-h-11 gap-2; }
  .filter-clear { position: static; transform: none; flex-shrink: 0; }
  .field-label.date-field { grid-template-columns: 2em minmax(0, 1fr); gap: 8px; }
  .hint { overflow-wrap: anywhere; }
}
.people-modes { @apply grid gap-2; }
.people-modes :deep(.n-radio-group) { display: flex; }
.people-modes :deep(.n-radio-button) { @apply flex-1 px-1 text-center whitespace-nowrap; }
</style>
