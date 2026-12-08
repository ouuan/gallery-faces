<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useId } from 'vue';
import { Aperture, CalendarDays, Check, Gauge, Grid2X2, Hash, ScanFace, Users } from '@lucide/vue';
import { useMessage } from 'naive-ui';
import GameRoomSettings from './GameRoomSettings.vue';
import GameRoundHint from './GameRoundHint.vue';
import GameFilterEditor from './GameFilterEditor.vue';
import { useLibrary } from './store';
import { coloredTeams, teamMembers } from './game-setup';
import { defaultGrid } from './face-grid';
import { parseRules } from './game-rules';
import { useConfirm } from './confirm';
import type { Settings } from './use-game-room';
import { emptyFilter, type Filter } from './filters';

const props = defineProps<{ history?: boolean; solo?: boolean; loading?: boolean; tooFewPeople: boolean }>();
const settings = defineModel<Settings>({ required: true });
const filter = defineModel<Filter>('filter', { required: true });
const emptySelection = defineModel<boolean>('emptySelection', { required: true });
const library = useLibrary(), message = useMessage(), confirm = useConfirm(), id = useId();
const chosenView = ref<boolean>(), rosterReady = ref(false), preferredTeams = ref<number[]>([]);
const teams = computed(() => coloredTeams(library.people, library.groups));
const hard = computed(() => props.history ? settings.value.cropped : settings.value.grid);
const difficulties = computed(() => props.history ? [
  { icon: CalendarDays, mode: '完整全图', hint: '看完整图片，可从人物、服装、场景推测发布日期' },
  { icon: ScanFace, mode: '截取人脸', hint: '只凭人脸，猜发布日期' },
] : [
  { icon: ScanFace, mode: '直接显示', hint: '直接看完整人脸，认出人物' },
  { icon: Grid2X2, mode: '逐格显示', hint: '逐格揭开，看最少几格能认出来' },
]);
const roundGroups = computed(() => [[15, 25, 50], props.history ? [0] : [0, -1]]);
const rounds = computed(() => roundGroups.value.flat());
const round = computed(() => settings.value.single_life ? -1 : settings.value.round_limit);
const roundLabel = (value: number) => value === -1 ? '一命' : value === 0 ? '无尽' : `${value} 题`;
const roundSettings = (value: number) => ({ round_limit: Math.max(0, value), single_life: value === -1, allow_late_join: value !== -1 });
const selectedTeams = computed(() => {
  const members = new Set(filter.value.people);
  const matches = teams.value.filter(team => team.members.every(member => members.has(member)));
  const preferred = matches.filter(team => preferredTeams.value.includes(team.id));
  if (teamMembers(preferred).length === members.size) return preferred;
  return teamMembers(matches).length === members.size ? matches : [];
});
const memberTeamId = ref<number>();
const memberTeam = computed(() => teams.value.find(team => team.id === memberTeamId.value));
const partialTeam = computed(() => {
  if (selectedTeams.value.length || !filter.value.people.length) return;
  const matches = teams.value.filter(team => filter.value.people.every(person => team.members.includes(person)));
  return matches.find(team => preferredTeams.value.includes(team.id)) ?? matches[0];
});
const selectableTeam = computed(() => selectedTeams.value.length === 1 ? selectedTeams.value[0] : undefined);
const memberOptions = computed(() => library.people.filter(person => person.groups.some(group => group.id === memberTeamId.value)));
const peopleLabel = computed(() => emptySelection.value ? '未选人物' : selectedTeams.value.length ? `${selectedTeams.value.length} 个分组`
  : filter.value.people.length ? `自选 ${filter.value.people.length} 人` : '不限人物');
const allTeamsSelected = computed(() => teams.value.length > 0 && selectedTeams.value.length === teams.value.length);
function setPeople(people: number[]) {
  emptySelection.value = !people.length;
  filter.value = { ...filter.value, people };
}
function updateFilter(value: Filter) {
  if (value.people.length) emptySelection.value = false;
  else if (!props.history && filter.value.people.length) emptySelection.value = true;
  filter.value = value;
}
function setTeams(selection: typeof teams.value) {
  preferredTeams.value = selection.map(team => team.id);
  setPeople(teamMembers(selection));
}
function toggleMember(person: number) {
  const people = filter.value.people;
  setPeople(people.includes(person) ? people.filter(id => id !== person) : [...people, person].sort((left, right) => left - right));
}
function toggleAll() {
  if (memberTeam.value) setPeople(filter.value.people.length === memberTeam.value.members.length ? [] : teamMembers([memberTeam.value]));
  else setTeams(allTeamsSelected.value ? [] : teams.value);
}
function toggleMemberView() {
  if (memberTeam.value) {
    setTeams([memberTeam.value]);
    memberTeamId.value = undefined;
  } else memberTeamId.value = selectableTeam.value?.id;
}
function selectTeam(teamId: number) {
  const ids = new Set(selectedTeams.value.map(team => team.id));
  if (ids.has(teamId)) ids.delete(teamId); else ids.add(teamId);
  setTeams(teams.value.filter(team => ids.has(team.id)));
}
const advancedDetails = computed(() => {
  const rules = settings.value, scope = filter.value;
  return [
    rules.answer_seconds !== 15 && `每题 ${rules.answer_seconds} 秒`, !props.history && !rules.cropped && '含人脸周围',
    !props.history && rules.grid && (rules.grid_size !== defaultGrid.grid_size || rules.grid_cells !== rules.grid_size ** 2 || rules.grid_seconds !== defaultGrid.grid_seconds) && `${rules.grid_size}×${rules.grid_size} · 揭开 ${rules.grid_cells} 格 · 每格 ${rules.grid_seconds} 秒`,
    scope.publishers.length > 0 && `${scope.publishers.length} 个发布者`, (scope.start || scope.end) && '已限发布日期',
    scope.people.length > 1 && scope.match === 'all' && '全部同框', scope.people.length > 0 && scope.onlySelected && '仅限所选',
    props.history && !rules.cropped && scope.include_no_faces && '含无人脸图片',
    !props.solo && rules.continue_seconds !== 10 && (rules.continue_seconds ? `切题等待 ${rules.continue_seconds} 秒` : '全员确认切题'),
    !props.solo && !rules.single_life && !rules.allow_late_join && '限开局前加入',
  ].filter(Boolean);
});
const summary = computed(() => [hard.value ? '困难' : '简单', roundLabel(round.value), peopleLabel.value, ...advancedDetails.value].join(' · '));
const customPeople = computed(() => !emptySelection.value && !selectedTeams.value.length && !partialTeam.value);
const customRules = computed(() => advancedDetails.value.length > 0 || !rounds.value.includes(round.value) ||
  filter.value.match !== 'any' || filter.value.onlySelected || filter.value.include_no_faces || customPeople.value);
const full = computed(() => chosenView.value ?? (!props.loading && rosterReady.value && customRules.value));
async function moveTab(value: boolean) {
  if (value === full.value || !rosterReady.value || props.loading) return;
  if (!value) {
    if (customRules.value && !await confirm('切换到快捷设置会丢弃无法表示的自定义设置，是否继续？')) {
      document.getElementById(`${id}-tab-true`)?.focus();
      return;
    }
    memberTeamId.value = partialTeam.value?.id;
    const defaults = parseRules({}, !!props.history);
    settings.value = { ...defaults, [props.history ? 'cropped' : 'grid']: hard.value,
      ...roundSettings(rounds.value.includes(round.value) ? round.value : defaults.round_limit) };
    const people = customPeople.value ? teamMembers(teams.value) : filter.value.people;
    filter.value = { ...emptyFilter(), people };
    emptySelection.value = !people.length;
  }
  chosenView.value = value;
  await nextTick();
  document.getElementById(`${id}-tab-${value}`)?.focus();
}
onMounted(async () => {
  const loadingDefaults = props.loading;
  try { await library.load(); }
  catch (error) { if (!loadingDefaults) message.error((error as Error).message); }
  await nextTick();
  rosterReady.value = true;
  memberTeamId.value ??= partialTeam.value?.id;
  chosenView.value ??= full.value;
});
</script>

<template>
  <section class="challenge-setup" aria-label="玩法设置">
    <div class="setup-title"><h2><Aperture :size="21" aria-hidden="true" />玩法设置</h2>
      <div role="tablist" aria-label="设置视图" @keydown.left.prevent="moveTab(!full)" @keydown.right.prevent="moveTab(!full)" @keydown.home.prevent="moveTab(false)" @keydown.end.prevent="moveTab(true)">
        <button v-for="view in [false, true]" :key="String(view)" :id="`${id}-tab-${view}`" role="tab" type="button" :disabled="loading || !rosterReady" :aria-selected="view === full" :tabindex="view === full ? 0 : -1" :aria-controls="`${id}-panel`" @click="moveTab(view)">{{ view ? '完整设置' : '快捷设置' }}</button></div>
    </div>
    <div :id="`${id}-panel`" role="tabpanel" :aria-labelledby="`${id}-tab-${full}`">
    <div v-if="full" class="setup-panes"><GameRoomSettings v-model="settings" :history="history" :solo="solo" />
      <div><GameFilterEditor :model-value="filter" :face="!history || settings.cropped" @update:model-value="updateFilter" />
        <button v-if="emptySelection" type="button" class="text-button" @click="emptySelection = false">使用全部人物</button></div>
    </div>
    <div v-else class="setup-panes"><div>
      <fieldset><legend><Gauge :size="17" aria-hidden="true" />难度</legend><div class="difficulty-options">
        <label v-for="(option, index) in difficulties" :key="option.mode" class="difficulty" :class="{ picked: hard === !!index }">
          <input type="radio" :name="id + '-difficulty'" :checked="hard === !!index" @change="settings = { ...settings, [history ? 'cropped' : 'grid']: !!index }" />
          <component :is="option.icon" :size="25" aria-hidden="true" /><strong>{{ index ? '困难' : '简单' }}</strong><span>{{ option.mode }}</span><small>{{ option.hint }}</small>
        </label></div></fieldset>
      <fieldset><legend><Hash :size="17" aria-hidden="true" />局数</legend><div class="round-options">
        <span v-for="group in roundGroups" :key="group[0]" :class="group[0] === 0 ? 'round-modes' : 'round-counts'">
          <label v-for="value in group" :key="value" :class="{ picked: round === value }"><input type="radio" :name="id + '-round'" :checked="round === value" @change="settings = { ...settings, ...roundSettings(value) }" />{{ roundLabel(value) }}</label>
        </span>
      </div><GameRoundHint :limit="settings.round_limit" :single-life="settings.single_life" /></fieldset></div>
      <fieldset :aria-labelledby="id + '-teams'"><legend class="teams-heading"><Users :size="17" aria-hidden="true" /><span :id="id + '-teams'">{{ memberTeam?.name ?? '题库范围' }}</span>
        <span v-if="!loading && teams.length" class="scope-actions">
          <button type="button" class="text-button" @click="toggleAll">{{ (memberTeam ? filter.people.length === memberTeam.members.length : allTeamsSelected) ? '取消全选' : '全选' }}</button>
          <button v-if="memberTeam || selectableTeam" type="button" class="text-button" @click="toggleMemberView">{{ memberTeam ? '选用整组' : '选择人物' }}</button>
        </span></legend>
        <p v-if="loading" role="status">正在读取人物分组…</p>
        <div v-else-if="memberTeam" class="team-options" :style="{ '--team-color': memberTeam.color ?? undefined }"><button v-for="person in memberOptions" :key="person.id" type="button" :aria-pressed="filter.people.includes(person.id)" @click="toggleMember(person.id)">
          <span>{{ person.name }}</span><Check :size="17" aria-hidden="true" />
        </button></div>
        <div v-else class="team-options"><button v-for="team in teams" :key="team.id" type="button" :aria-pressed="selectedTeams.some(item => item.id === team.id)" :style="{ '--team-color': team.color ?? undefined }" @click="selectTeam(team.id)">
          <i aria-hidden="true" /><span><strong>{{ team.name }}</strong><small>{{ team.members.length }} 人</small></span><Check :size="17" aria-hidden="true" />
        </button></div>
        <p v-if="history && !loading && memberTeam && emptySelection">请至少选择一位人物</p>
        <p v-else-if="!loading && !memberTeam && (emptySelection || !teams.length)">{{ teams.length ? '请选择分组，或在完整设置中选择人物' : '暂无已设色的人物分组，可在完整设置中选择人物' }}</p>
      </fieldset>
    </div>
    </div>
  </section>
  <div class="launch-row"><div><strong aria-label="开局摘要">{{ summary }}</strong><div v-if="rosterReady && !loading && tooFewPeople" role="status">请至少选择两位人物</div></div><slot /></div>
</template>

<style scoped>
.challenge-setup { border: 1px solid var(--line); border-radius: 14px; background: var(--panel); overflow: hidden; }
.setup-title, .launch-row { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding: 16px 24px; }
.setup-title h2 svg { color: var(--accent); }
[role=tablist] { display: flex; gap: 2px; }
[role=tab] { min-height: 44px; padding-inline: 10px; border: 0; border-bottom: 2px solid transparent; color: var(--muted); background: transparent; }
[role=tab][aria-selected=true] { border-color: var(--accent); color: var(--accent); font-weight: 700; }
h2, legend { display: flex; align-items: center; gap: 8px; margin: 0; }
.setup-panes { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 30px; padding: 0 24px 24px; }
fieldset { margin: 0; padding: 0; min-width: 0; border: 0; }
fieldset + fieldset { margin-top: 22px; }
legend { margin-bottom: 10px; font-weight: 650; }
.teams-heading { width: 100%; flex-wrap: wrap; overflow-wrap: anywhere; }
.scope-actions { display: flex; gap: 8px; margin-inline-start: auto; }
.scope-actions button { min-height: 24px; padding: 0 4px; }
.round-options, .difficulty-options, .team-options { display: flex; flex-wrap: wrap; gap: 8px; }
.round-counts { display: contents; }
.round-modes { display: inline-flex; gap: inherit; white-space: nowrap; }
.difficulty-options, .team-options { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 9rem), 1fr)); }
.round-options label, .difficulty, .team-options button { position: relative; border: 1px solid var(--line); border-radius: 9px; background: var(--panel); color: var(--text); cursor: pointer; }
label input { position: absolute; opacity: 0; width: 1px; height: 1px; }
label:has(input:focus-visible) { outline: 2px solid var(--accent); outline-offset: 2px; }
.round-options label { display: inline-flex; align-items: center; min-height: 44px; padding: 6px 13px; font-weight: 650; }
.difficulty { display: grid; grid-template-columns: auto 1fr; gap: 4px 9px; align-content: start; align-items: center; padding: 14px; }
.difficulty strong { font-size: 1.15rem; } .difficulty span, .difficulty small { grid-column: 1/-1; }
.difficulty span { font-weight: 600; margin-top: 5px; } small, fieldset p { color: var(--muted); }
.picked { border-color: var(--accent) !important; background: var(--selection) !important; color: var(--accent) !important; }
.team-options button { display: flex; align-items: center; gap: 10px; text-align: start; padding: 10px 12px; min-height: 55px; }
.team-options i { flex: none; width: 12px; height: 12px; border-radius: 50%; background: var(--team-color); outline: 1px solid var(--muted); }
.team-options span { display: grid; overflow-wrap: anywhere; } .team-options svg { flex: none; margin-left: auto; visibility: hidden; }
.team-options [aria-pressed=true] { background: color-mix(in srgb, var(--team-color) 13%, var(--panel)); } .team-options [aria-pressed=true] svg { visibility: visible; }
.launch-row { border-top: 1px solid var(--line); padding-inline: 0; }
@media (max-width: 700px) { .setup-panes { grid-template-columns: 1fr; padding: 0 16px 16px; gap: 20px; } .setup-title { padding: 12px 16px; } .launch-row { padding: 12px 0; } }
</style>
