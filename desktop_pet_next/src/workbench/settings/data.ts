import type { HostState, WorkbenchHost } from "../transport/api";

/**
 * Settings views read through the native admin transport: Rust validates the
 * origin, the bound bot and the path prefix before a request leaves the client.
 * Nothing here widens that allowlist — an unlisted path fails honestly.
 *
 * Open read-only routes are a second channel, not an admin request: the petdesk
 * bridge (`/pet/health`, `/pet/resource-manifest`) and the pet window's own
 * `/resource-manifest` are unauthenticated by backend design, so they go through
 * the ordinary client fetch. Sending them through `admin` returns
 * "鉴权目标不允许", because `/pet/` is deliberately outside that allowlist.
 */
export interface SettingsData {
  get<T = Record<string, any>>(path: string, query?: Record<string, string | number | boolean>): Promise<T>;
  post<T = Record<string, any>>(
    path: string,
    body: Record<string, unknown>,
    query?: Record<string, string | number | boolean>,
  ): Promise<T>;
  put?<T = Record<string, any>>(
    path: string,
    body: Record<string, unknown>,
    query?: Record<string, string | number | boolean>,
  ): Promise<T>;
  delete?<T = Record<string, any>>(
    path: string,
    query?: Record<string, string | number | boolean>,
  ): Promise<T>;
  /** Open read-only GET: no admin credential, no allowlist prefix. */
  read<T = Record<string, any>>(path: string, query?: Record<string, string | number | boolean>): Promise<T>;
}

export function settingsPath(state: HostState, path: string, query: Record<string, string | number | boolean> = {}) {
  const base = `${state.backendUrl.replace(/\/+$/, "")}/api/bots/${encodeURIComponent(state.boundBotId)}`;
  const target = new URL(base + path);
  for (const [key, value] of Object.entries(query)) target.searchParams.set(key, String(value));
  return target.href;
}

export function createSettingsData(host: WorkbenchHost, state: HostState): SettingsData {
  const send = async (
    method: "GET" | "POST" | "PUT" | "DELETE",
    path: string,
    query: Record<string, string | number | boolean>,
    body?: Record<string, unknown>,
  ) => {
    if (!host.admin) throw new Error("当前客户端不支持在书桌内读取设置数据。");
    const result = await host.admin({
      url: settingsPath(state, path, query),
      method,
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    let payload: any = null;
    try {
      payload = JSON.parse(result.body || "null");
    } catch {
      payload = null;
    }
    if (!result.ok || result.httpStatus >= 400 || payload?.ok === false) {
      throw new Error(
        String(payload?.reason || result.reason || `请求失败（HTTP ${result.httpStatus}）`),
      );
    }
    return payload;
  };

  return {
    async get<T>(path: string, query: Record<string, string | number | boolean> = {}) {
      return (await send("GET", path, query)) as T;
    },
    async post<T>(
      path: string,
      body: Record<string, unknown>,
      query: Record<string, string | number | boolean> = {},
    ) {
      return (await send("POST", path, query, body)) as T;
    },
    async put<T>(
      path: string,
      body: Record<string, unknown>,
      query: Record<string, string | number | boolean> = {},
    ) {
      return (await send("PUT", path, query, body)) as T;
    },
    async delete<T>(path: string, query: Record<string, string | number | boolean> = {}) {
      return (await send("DELETE", path, query)) as T;
    },
    async read<T>(path: string, query: Record<string, string | number | boolean> = {}) {
      if (typeof host.fetch !== "function") {
        throw new Error("当前客户端不支持在书桌内读取设置数据。");
      }
      const response = await host.fetch(settingsPath(state, path, query), {
        method: "GET",
        cache: "no-store",
      });
      let payload: any = null;
      try {
        payload = JSON.parse((await response.text()) || "null");
      } catch {
        payload = null;
      }
      if (!response.ok || payload?.ok === false) {
        throw new Error(String(payload?.reason || `请求失败（HTTP ${response.status}）`));
      }
      return payload as T;
    },
  };
}
