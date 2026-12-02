const prefix = 'game:room:';
const retention = 24 * 60 * 60 * 1000;
type Game = 'face' | 'history';
type Credential = { token: string; accessedAt: number };

export const roomCredentialKey = (game: Game, code: string) => `${prefix}${game}:${code}`;
const legacyKey = (key: string) => key.slice(prefix.length).replace(':', '-room:');

function stored(key: string): Credential | null {
  try {
    const value = JSON.parse(localStorage.getItem(key) ?? 'null');
    return typeof value?.token === 'string' && value.token && Number.isFinite(value.accessedAt) ? value : null;
  } catch {
    return null;
  }
}

export function pruneRoomCredentials() {
  const now = Date.now();
  for (const key of Object.keys(localStorage)) {
    if (!key.startsWith(prefix)) continue;
    const credential = stored(key);
    if (!credential || now - credential.accessedAt >= retention) {
      sessionStorage.removeItem(legacyKey(key));
      localStorage.removeItem(key);
    }
  }
}

export function readRoomCredential(key: string, migrate = true) {
  pruneRoomCredentials();
  const legacyToken = migrate ? sessionStorage.getItem(legacyKey(key)) : null;
  const token = stored(key)?.token;
  if (legacyToken && !token) saveRoomCredential(key, legacyToken);
  sessionStorage.removeItem(legacyKey(key));
  return token ?? legacyToken ?? '';
}

export function saveRoomCredential(key: string, token: string) {
  localStorage.setItem(key, JSON.stringify({ token, accessedAt: Date.now() }));
}

export function refreshRoomCredential(key: string, token: string) {
  pruneRoomCredentials();
  if (stored(key)?.token !== token) return false;
  saveRoomCredential(key, token);
  return true;
}

export function forgetRoomCredential(key: string, token: string) {
  sessionStorage.removeItem(legacyKey(key));
  if (stored(key)?.token === token) localStorage.removeItem(key);
}
