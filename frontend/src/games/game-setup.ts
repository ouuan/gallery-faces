import type { Person } from '../api/api';
import { groupPeople, type PeopleGroup } from '../people/person-groups';

export function coloredTeams(people: Person[], groups: PeopleGroup[]) {
  return groupPeople(people, groups).filter(group => group.color);
}

export function teamMembers(teams: { members: Person[] }[]) {
  const ids = teams.flatMap(team => team.members.map(person => person.id));
  return [...new Set(ids)].sort((left, right) => left - right);
}
