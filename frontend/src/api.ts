const TOKEN_KEY = "admin_token";

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || "";
}
export function setToken(token: string) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

function errorMessage(data: any, status: number): string {
  const d = data?.detail ?? data?.message ?? data?.error;
  if (typeof d === "string" && d) return d;
  if (Array.isArray(d)) {
    const parts = d
      .map((item) => (typeof item === "string" ? item : item?.msg || JSON.stringify(item)))
      .filter(Boolean);
    if (parts.length) return parts.join("; ");
  }
  if (d && typeof d === "object") return JSON.stringify(d);
  if (status === 401) return "Session expired. Please sign in again.";
  if (status === 404) return "This feature is not available on the server yet (404).";
  return `Request failed (${status})`;
}

export async function api<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${getToken()}`,
        ...(options.headers || {}),
      },
    });
  } catch {
    throw new Error("Network error — could not reach the server. Check your connection and try again.");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && getToken()) {
      setToken("");
      window.dispatchEvent(new Event("auth-expired"));
    }
    throw new Error(errorMessage(data, res.status));
  }
  return data as T;
}

export const post = <T = any>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
export const put = <T = any>(path: string, body: unknown) =>
  api<T>(path, { method: "PUT", body: JSON.stringify(body) });
export const del = <T = any>(path: string) => api<T>(path, { method: "DELETE" });
