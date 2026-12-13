import type { components } from "../api/schema";
import type { Person } from "../api/api";
import { t } from "../shared/locale";

export type GroupName = components["schemas"]["GroupName"];
export type SelectedGroup = number | GroupName;

export const emptyGroup = () => ({ name: "", name_ja: "" });

export type PeopleGroup = {
  id: number;
  name: string;
  name_ja?: string | null;
  color?: string | null;
  display_order?: number;
  person_ids?: number[];
};

export function groupPeople(people: Person[], groups: PeopleGroup[]) {
  const sections = [...groups, { id: 0, name: t("未分组") }].map((group) => ({
    ...group, members: [] as Person[],
  }));
  const byId = new Map(sections.map((section) => [section.id, section]));
  for (const person of people) {
    if (!person.groups.length) byId.get(0)!.members.push(person);
    for (const group of person.groups) byId.get(group.id)?.members.push(person);
  }
  for (const section of sections) {
    if (!section.person_ids) continue;
    const rank = new Map(section.person_ids.map((id, index) => [id, index]));
    section.members.sort((a, b) => (rank.get(a.id) ?? Infinity) - (rank.get(b.id) ?? Infinity));
  }
  return sections.filter((section) => section.members.length);
}

export function personGroupPayload(selected: SelectedGroup[], draft: GroupName) {
  const newGroups = selected.filter((group): group is GroupName => typeof group !== "number");
  return {
    group_ids: selected.filter((group): group is number => typeof group === "number"),
    new_groups: draft.name.trim() ? [...newGroups, draft] : newGroups,
  };
}
