export type RoomPlayer = { id: number; name: string };

export function duplicatePlayerId(player: RoomPlayer, players: readonly RoomPlayer[]) {
  return players.some(other => other.id !== player.id && other.name === player.name) ? player.id : undefined;
}

export function playerLabel(player: RoomPlayer, players: readonly RoomPlayer[]) {
  const id = duplicatePlayerId(player, players);
  return id === undefined ? player.name : `${player.name}（${id}号）`;
}
