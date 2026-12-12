import { ja, t } from "../shared/locale";
import type { components } from './schema';
export type PublicFace = components['schemas']['PublicFace'];
export function facePosition(box: number[], width: number, height: number) {
  return { left: `${100 * box[0]! / width}%`, top: `${100 * box[1]! / height}%`,
    width: `${100 * box[2]! / width}%`, height: `${100 * box[3]! / height}%` };
}
export class ApiError extends Error {
  constructor(message: string, public status: number, public retryAfter: number, public headers?: Headers) { super(message); }
}
export async function api<T = any>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const response = await fetch("/api/v1" + path, {
    ...options,
    headers: {
      ...(options.body instanceof FormData
        ? {}
        : { "Content-Type": "application/json" }),
      "X-Gallery-Request": "1",
      ...options.headers,
    },
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const fallback = ja ? `リクエストに失敗しました (${response.status})` : `请求失败 (${response.status})`;
    const detail = response.status === 414 && /^\/(gallery|posts|admin\/images)\?/.test(path)
      ? '筛选链接过长，请减少选中的人物或发布者' : error.detail;
    throw new ApiError(
      typeof detail === 'string' ? t(detail, fallback) : fallback,
      response.status,
      Number(response.headers.get("Retry-After")) || 0,
      response.headers,
    );
  }
  return response.json();
}
export const send = (path: string, body: unknown, method = "POST") =>
  api(path, { method, body: JSON.stringify(body) });
export type Person = {
  id: number;
  name: string;
  name_ja?: string | null;
  groups: { id: number; name: string; name_ja?: string | null }[];
  accounts: { platform: string; username: string }[];
  photo_group_count: number;
  reference_count: number;
  avatar_reference_id: number | null;
};
export type Source = {
  key?: string;
  id?: number;
  post_id?: number;
  platform: string;
  author: string;
  author_name?: string | null;
  published_at: string;
  url: string;
  post_text?: string | null;
  coauthors?: { username: string; full_name?: string | null }[];
};
export const platformLabel = (platform?: string) =>
  platform === "x"
    ? "X"
    : platform === "instagram"
      ? "Instagram"
      : platform || "";
export const restoreSourceLabel = (source: string) => source === 'local' ? '挂载目录' : platformLabel(source);
export function publisherLabel(source: Source, people: Person[]) {
  const linked = people.filter((person) =>
    person.accounts.some(
      (account) =>
        account.platform === source.platform &&
        account.username.toLowerCase() === source.author?.toLowerCase(),
    ),
  );
  return (
    linked.map((person) => person.name).join("、") ||
    source.author_name?.trim() ||
    source.author ||
    t("缺少发布者")
  );
}
export type DetailSource = Source & { images: { image_id: number; width: number; height: number }[] };
export type PhotoMember = { id: number; width: number; height: number; image_url: string; thumbnail_url: string };
export type Photo = {
  faces?: PublicFace[];
  image_url: string;
  thumbnail_url: string;
  download_url: string;
  id: number;
  image_id: number;
  width: number;
  height: number;
  people: { id: number; name: string }[];
  source_count: number;
  pending_feedback_count?: number;
  matched_source: Source;
  sources?: DetailSource[];
  earliest_source?: Source;
  members?: PhotoMember[];
  alignments?: components['schemas']['PairAlignment'][];
};
export const dateLabel = (value: string | null | undefined) =>
  !value ? t("缺少日期") :
  new Intl.DateTimeFormat(ja ? "ja-JP" : "zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).format(new Date(value));

export type ImportResult = { value: string; status: "queued" | "duplicate" | "invalid"; task_id?: number };
