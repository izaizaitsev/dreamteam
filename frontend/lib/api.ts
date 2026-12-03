import type { DraftProgress } from "./types";

export async function readApiResponse<T>(response: Response): Promise<T> {
  const raw = await response.text();
  let payload: unknown;
  try {
    payload = raw ? JSON.parse(raw) : null;
  } catch {
    payload = null;
  }
  if (!response.ok) {
    const detail = (payload as { detail?: unknown } | null)?.detail;
    throw new Error(typeof detail === "string" ? detail : raw.trim() || response.statusText || `HTTP ${response.status}`);
  }
  if (payload === null) throw new Error("Сервер вернул ответ без JSON");
  return payload as T;
}

async function apiFetch(path: string, options: RequestInit = {}): Promise<Response> {
  const headers = new Headers(options.headers);
  if (options.body && !(options.body instanceof FormData)) headers.set("Content-Type", "application/json");
  headers.set("X-Requested-With", "DreamTeam");
  const response = await fetch(path, { ...options, headers, cache: "no-store" });
  if (response.status === 401) window.dispatchEvent(new Event("session-expired"));
  return response;
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  return readApiResponse<T>(await apiFetch(path, options));
}

type DraftEvent<T> = ({ type: "progress" } & DraftProgress) |
  { type: "result"; data: T } | { type: "error"; detail: string };

export async function draftRequest<T>(path: string, method: "POST" | "PUT", payload: unknown,
  onProgress: (progress: DraftProgress) => void): Promise<T> {
  const response = await apiFetch(path, {
    method, body: JSON.stringify(payload), headers: { Accept: "application/x-ndjson" },
  });
  if (!response.ok || !response.headers.get("Content-Type")?.includes("application/x-ndjson")) {
    return readApiResponse<T>(response);
  }
  if (!response.body) throw new Error("Сервер вернул пустой ответ");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let remainder = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      const lines = (remainder + decoder.decode(value, { stream: !done })).split("\n");
      remainder = done ? "" : (lines.pop() ?? "");
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line) as DraftEvent<T>;
        if (event.type === "result") return event.data;
        if (event.type === "error") throw new Error(event.detail);
        onProgress(event);
      }
      if (done) throw new Error("Связь с сервером прервалась до получения результата");
    }
  } finally {
    reader.releaseLock();
  }
}

export function post<T>(path: string, payload?: unknown) {
  return request<T>(path, { method: "POST", body: payload === undefined ? undefined : JSON.stringify(payload) });
}

export function put<T>(path: string, payload: unknown) {
  return request<T>(path, { method: "PUT", body: JSON.stringify(payload) });
}

export async function download(path: string, filename: string): Promise<void> {
  const headers = new Headers();
  headers.set("X-Requested-With", "DreamTeam");
  const response = await fetch(path, { headers, cache: "no-store" });
  if (!response.ok) {
    let detail = "Не удалось скачать файл";
    try {
      const data = await response.json();
      if (typeof data.detail === "string") detail = data.detail;
    } catch { /* keep generic message */ }
    throw new Error(detail);
  }
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
