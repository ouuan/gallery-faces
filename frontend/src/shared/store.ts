import { ja } from "./locale";
import type { PeopleGroup } from "../people/person-groups";
import { defineStore } from "pinia";
import { ref, computed } from "vue";
import {
  api,
  publisherLabel,
  type Person,
  type Source,
} from "../api/api";
export type PublisherCandidate = {
  platform: string;
  username: string;
  label: string;
};
function cachedList<T>(read: () => Promise<T>, apply: (result: T) => void) {
  let freshUntil = 0;
  let pending: Promise<void> | undefined;
  function invalidate() {
    freshUntil = 0;
    pending = undefined;
  }
  async function load() {
    if (pending) return pending;
    if (Date.now() < freshUntil) return;
    const request = read().then(result => {
      if (pending !== request) return;
      apply(result);
      freshUntil = Date.now() + 5 * 60_000;
    });
    pending = request;
    try { await request; } finally { if (pending === request) pending = undefined; }
  }
  return { load, invalidate };
}
export const useLibrary = defineStore("library", () => {
  const people = ref<Person[]>([]),
    groups = ref<PeopleGroup[]>([]),
    publisherCandidates = ref<PublisherCandidate[]>([]),
    siteTitle = ref("Gallery Faces"),
    theme = ref(localStorage.getItem("theme") || "system"),
    systemDark = ref(matchMedia("(prefers-color-scheme: dark)").matches);
  matchMedia("(prefers-color-scheme: dark)").addEventListener(
    "change",
    (e) => (systemDark.value = e.matches),
  );
  const dark = computed(
    () =>
      theme.value === "dark" || (theme.value === "system" && systemDark.value),
  );
  let siteLoaded = false;
  let siteRequest: Promise<void> | null = null;
  type Group = (typeof groups.value)[number];
  const library = cachedList(
    () => Promise.all([api<Person[]>("/people"), api<Group[]>("/groups")]),
    ([persons, collections]) => {
      people.value = persons.map(p => ({ ...p, name: ja ? p.name_ja || p.name : p.name }));
      groups.value = collections.map(g => ({ ...g, name: ja ? g.name_ja || g.name : g.name }));
    },
  );
  const candidates = cachedList(
    () => api<PublisherCandidate[]>("/publisher-candidates"),
    result => { publisherCandidates.value = result; },
  );
  function mergeGroups(changed: Group[] = []) {
    library.invalidate();
    for (const group of changed) {
      const index = groups.value.findIndex(item => item.id === group.id);
      if (index < 0) groups.value.push(group);
      else groups.value[index] = group;
    }
    groups.value.sort((a, b) => (a.display_order ?? a.id) - (b.display_order ?? b.id));
    const rank = new Map(groups.value.map((group, index) => [group.id, index]));
    for (const person of people.value)
      person.groups.sort((a, b) => rank.get(a.id)! - rank.get(b.id)!);
  }
  function applyPerson(result: { person?: Person; groups?: Group[] }) {
    mergeGroups(result.groups);
    if (!result.person) return;
    candidates.invalidate();
    const person = result.person;
    const index = people.value.findIndex(item => item.id === person.id);
    if (index < 0) people.value.push(person);
    else people.value[index] = person;
  }
  async function loadSite(force = false): Promise<void> {
    if (force && siteRequest) await siteRequest;
    if (siteRequest) return siteRequest;
    if (siteLoaded && !force) return;
    siteRequest = (async () => {
      const site = await api("/site");
      siteTitle.value = site.site_title || "Gallery Faces";
      siteLoaded = true;
    })();
    try { await siteRequest; } finally { siteRequest = null; }
  }
  function setTheme(value: string) {
    theme.value = value;
    localStorage.setItem("theme", value);
  }
  function publisherName(source: Source) {
    return publisherLabel(source, people.value);
  }
  return {
    people,
    groups,
    publisherCandidates,
    siteTitle,
    theme,
    dark,
    load: library.load,
    invalidateLibrary: library.invalidate,
    loadSite,
    loadPublisherCandidates: candidates.load,
    invalidatePublisherCandidates: candidates.invalidate,
    setTheme,
    publisherName,
    applyPerson, mergeGroups,
  };
});
