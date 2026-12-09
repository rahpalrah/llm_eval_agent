// Fetch wrapper for /v1. Only talks to the EvalPlane API with the session API key.
const KEY = "ep_key", BASE = "ep_base";

export class ApiError extends Error {
  constructor(status, code, message, details) {
    super(message);
    this.status = status; this.code = code; this.details = details;
  }
}

export const session = {
  get key() { return sessionStorage.getItem(KEY); },
  get base() { return sessionStorage.getItem(BASE) || ""; },
  set(key, base) { sessionStorage.setItem(KEY, key); sessionStorage.setItem(BASE, (base || "").replace(/\/+$/, "")); },
  clear() { sessionStorage.removeItem(KEY); sessionStorage.removeItem(BASE); },
};

const uid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random());

function qs(q) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(q || {})) if (v !== undefined && v !== null && v !== "") p.append(k, v);
  const s = p.toString();
  return s ? "?" + s : "";
}

export async function api(method, path, { query, body } = {}) {
  const headers = { Accept: "application/json", Authorization: "Bearer " + session.key };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["Idempotency-Key"] = uid();
  let res;
  try {
    res = await fetch(session.base + path + qs(query), { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    throw new ApiError(0, "network_error", "Cannot reach the API: " + e.message);
  }
  if (res.status === 401) window.dispatchEvent(new CustomEvent("ep-unauthorized"));
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { /* not JSON */ }
  if (!res.ok) {
    const e = data && data.error ? data.error : {};
    throw new ApiError(res.status, e.code || "http_" + res.status, e.message || res.statusText, e.details);
  }
  return data;
}

export const get = (path, query) => api("GET", path, { query });
export const post = (path, body) => api("POST", path, { body: body ?? {} });
export const patch = (path, body) => api("PATCH", path, { body });

/** GET that returns null when the endpoint is missing (404/405/501), for optional endpoints. */
export async function tryGet(path, query) {
  try { return await get(path, query); }
  catch (e) { if (e instanceof ApiError && [404, 405, 501].includes(e.status)) return null; throw e; }
}

/** Cursor-paginated list helper: returns {items, next(), hasMore}. */
export function pager(path, query = {}, limit = 25) {
  let cursor = null, more = true;
  return {
    get hasMore() { return more; },
    async next() {
      const page = await get(path, { ...query, limit, cursor });
      cursor = page.next_cursor || null;
      more = !!cursor;
      return page.data || [];
    },
  };
}
