import type { Person } from '../api/api';

export function coloredTeams(people: Person[], groups: { id: number; name: string; color?: string | null }[]) {
  return groups.filter(group => group.color).map(group => ({ ...group,
    members: people.filter(person => person.groups.some(item => item.id === group.id)).map(person => person.id),
  })).filter(group => group.members.length);
}

export function teamMembers(teams: { members: number[] }[]) {
  return [...new Set(teams.flatMap(team => team.members))].sort((left, right) => left - right);
}
