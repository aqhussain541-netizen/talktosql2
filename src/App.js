const API_BASE = "http://localhost:8000";

export function getToken() {
  return localStorage.getItem("token");
}

export function setToken(token) {
  if (token) localStorage.setItem("token", token);
  else localStorage.removeItem("token");
}

export function getStoredUser() {
  const raw = localStorage.getItem("user");
  return raw ? JSON.parse(raw) : null;
}

export function setStoredUser(user) {
  if (user) localStorage.setItem("user", JSON.stringify(user));
  else localStorage.removeItem("user");
}

async function request(path, options = {}) {
  const token = getToken();
  const res = await fetch(`${API_BASE}${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    ...options,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    if (res.status === 401) {
      setToken(null);
      setStoredUser(null);
    }
    throw new Error(body.detail || `Request failed: ${res.status}`);
  }
  return res.json();
}

export const api = {
  // Auth
  signup: (data) => request("/auth/signup", { method: "POST", body: JSON.stringify(data) }),
  login: (data) => request("/auth/login", { method: "POST", body: JSON.stringify(data) }),
  me: () => request("/auth/me"),

  // Connections
  listConnections: () => request("/connections"),
  createConnection: (data) =>
    request("/connections", { method: "POST", body: JSON.stringify(data) }),
  testConnection: (id) => request(`/connections/${id}/test`, { method: "POST" }),
  deleteConnection: (id) => request(`/connections/${id}`, { method: "DELETE" }),
  getSchema: (id) => request(`/connections/${id}/schema`),

  // Access rules
  listRules: (connectionId) => request(`/access-rules/${connectionId}`),
  addRule: (data) => request("/access-rules", { method: "POST", body: JSON.stringify(data) }),
  updateRule: (id, data) => request(`/access-rules/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
  deleteRule: (id) => request(`/access-rules/${id}`, { method: "DELETE" }),

  // Users
  listUsers: () => request("/users"),
  updateUserGroup: (userId, group) =>
    request(`/users/${userId}/group`, { method: "PATCH", body: JSON.stringify({ group }) }),
  listIdentityMaps: (connectionId) => request(`/identity-map/${connectionId}`),
  addIdentityMap: (data) => request("/identity-map", { method: "POST", body: JSON.stringify(data) }),
  updateIdentityMap: (id, data) => request(`/identity-map/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
  deleteIdentityMap: (id) => request(`/identity-map/${id}`, { method: "DELETE" }),

  // Capabilities (role-level feature gating, separate from column/row data rules)
  listCapabilities: (connectionId) => request(`/capabilities/${connectionId}`),
  setCapability: (data) => request("/capabilities", { method: "POST", body: JSON.stringify(data) }),
  deleteCapability: (id) => request(`/capabilities/${id}`, { method: "DELETE" }),
  myCapabilities: (connectionId, tableName) => request(`/capabilities/${connectionId}/me?table_name=${encodeURIComponent(tableName)}`),

  // Per-user capability overrides (exceptions to the group default)
  listCapabilityOverrides: (connectionId) => request(`/capability-overrides/${connectionId}`),
  setCapabilityOverride: (data) => request("/capability-overrides", { method: "POST", body: JSON.stringify(data) }),
  deleteCapabilityOverride: (id) => request(`/capability-overrides/${id}`, { method: "DELETE" }),

  // Chat
  createSession: (connectionId) =>
    request(`/chat/sessions?connection_id=${connectionId}`, { method: "POST" }),
  listSessions: (connectionId) => request(`/chat/sessions?connection_id=${connectionId}`),
  sendQuery: (payload) =>
    request("/chat/query", { method: "POST", body: JSON.stringify(payload) }),
  getHistory: (sessionId) => request(`/chat/history/${sessionId}`),

  // Admin
  getAuditLog: () => request("/audit-log"),
  clearCache: (connectionId) =>
    request(`/settings/clear-cache${connectionId ? `?connection_id=${connectionId}` : ""}`, { method: "POST" }),
};

