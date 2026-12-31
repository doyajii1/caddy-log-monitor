// Typed client for the FastAPI backend. Same origin in production; Vite proxies /api in dev.

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export type Range = "1h" | "24h" | "7d" | "30d" | "all";

export interface IpRow {
  ip: string;
  hits: number;
  first_seen: number;
  last_seen: number;
  c4xx: number;
  c5xx: number;
  hosts: string[];
  blocked: boolean;
  blocked_by: string | null;
}

export interface IpPage {
  items: IpRow[];
  total: number;
  page: number;
  page_size: number;
}

export interface EventRow {
  ts: number;
  host: string;
  method: string;
  uri: string;
  status: number;
  duration: number;
  size: number;
  ua: string;
}

export interface BlockRow {
  ip: string;
  note: string;
  created_at: number;
}

export interface ReloadStatus {
  status?: string;
  sha256?: string;
  message?: string;
  mtime: number;
}

export interface AppStatus {
  last_poll: number | null;
  last_poll_files: number | null;
  last_error: string | null;
  bad_lines: number;
  poll_seconds: number;
  retention_days: number;
  reload_file: ReloadStatus | null;
  last_reload: { at: number; message: string } | null;
  last_block_error: { at: number; message: string } | null;
  server_time: number;
}

export interface IpQuery {
  q: string;
  range: Range;
  sort: "last_seen" | "first_seen" | "hits" | "ip" | "c4xx" | "c5xx";
  order: "asc" | "desc";
  page: number;
  page_size: number;
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method, credentials: "same-origin", headers: {} };
  if (body !== undefined) {
    (init.headers as Record<string, string>)["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch(url, init);
  if (res.status === 204) return undefined as T;
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    if (res.status === 401 && url !== "/api/login") {
      window.dispatchEvent(new Event("clm:unauthorized"));
    }
    const detail = (data as { detail?: unknown } | null)?.detail;
    const message = typeof detail === "string" ? detail : `Request failed (${res.status})`;
    throw new ApiError(res.status, message);
  }
  return data as T;
}

export const api = {
  session: () => request<{ authenticated: boolean }>("GET", "/api/session"),
  login: (password: string) => request<{ ok: boolean }>("POST", "/api/login", { password }),
  logout: () => request<{ ok: boolean }>("POST", "/api/logout"),
  ips: (q: IpQuery) => {
    const p = new URLSearchParams({
      q: q.q,
      range: q.range,
      sort: q.sort,
      order: q.order,
      page: String(q.page),
      page_size: String(q.page_size),
    });
    return request<IpPage>("GET", `/api/ips?${p.toString()}`);
  },
  events: (ip: string, range: Range) =>
    request<{ ip: string; items: EventRow[] }>(
      "GET",
      `/api/ips/${encodeURIComponent(ip)}/events?range=${range}&limit=200`,
    ),
  blocks: () => request<{ items: BlockRow[] }>("GET", "/api/blocks"),
  block: (ip: string, note: string) =>
    request<{ ip: string }>("POST", "/api/blocks", { ip, note }),
  unblock: (ip: string) => request<{ ip: string }>("DELETE", `/api/blocks/${encodeURIComponent(ip)}`),
  status: () => request<AppStatus>("GET", "/api/status"),
  refresh: () => request<{ queued: boolean }>("POST", "/api/refresh", {}),
};
