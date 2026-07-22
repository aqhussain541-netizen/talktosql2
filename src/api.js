// In dev, Vite falls back to localhost:8000 automatically. In production, set
// VITE_API_URL in the frontend's .env (or build-time env) to the real deployed
// backend URL — e.g. VITE_API_URL=https://api.yourproduct.com
export const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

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
      // Only the API layer knows a request just got rejected as unauthenticated —
      // App.jsx listens for this to drop back to the login screen immediately
      // instead of the user only noticing on their next click.
      window.dispatchEvent(new CustomEvent("auth:expired"));
    }
    const detail = typeof body.detail === "string"
      ? body.detail
      : Array.isArray(body.detail)
        ? body.detail.map((e) => e.msg || JSON.stringify(e)).join("; ")
        : null;
    throw new Error(detail || `Request failed: ${res.status}`);
  }
  return res.json();
}

export const api = {
  // Auth
  signup: (data) => request("/auth/signup", { method: "POST", body: JSON.stringify(data) }),
  login: (data) => request("/auth/login", { method: "POST", body: JSON.stringify(data) }),
  me: () => request("/auth/me"),
  changePassword: (data) => request("/auth/change-password", { method: "POST", body: JSON.stringify(data) }),
  getAuthConfig: () => request("/auth/config"),
  updateVoiceSetting: (enabled) => request("/settings/voice", { method: "PATCH", body: JSON.stringify({ enabled }) }),
  getLlmConfig: () => request("/settings/llm-config"),
  updateLlmConfig: (data) => request("/settings/llm-config", { method: "PATCH", body: JSON.stringify(data) }),
  exchangeSsoCode: (code) => request("/auth/sso/exchange", { method: "POST", body: JSON.stringify({ code }) }),

  // Connections
  // organizationId is only meaningful for a super_admin caller (org-switcher —
  // see AdminView's connections org-picker): with none, super_admin gets an
  // empty list rather than an unbounded cross-org load; org_admin/member are
  // always scoped to their own org regardless of this param.
  listConnections: (organizationId) => {
    const qs = organizationId != null ? `?organization_id=${organizationId}` : "";
    return request(`/connections${qs}`);
  },
  createConnection: (data) =>
    request("/connections", { method: "POST", body: JSON.stringify(data) }),
  testConnection: (id) => request(`/connections/${id}/test`, { method: "POST" }),
  updateConnection: (id, data) =>
    request(`/connections/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
  getConnectionAccessGroups: (id) => request(`/connections/${id}/access-groups`),
  setConnectionAccessGroups: (id, groups) =>
    request(`/connections/${id}/access-groups`, { method: "PUT", body: JSON.stringify({ groups }) }),
  deleteConnection: (id) => request(`/connections/${id}`, { method: "DELETE" }),
  updateConnectionPrivacySettings: (id, sendResultRowsToLlm) =>
    request(`/connections/${id}/privacy-settings`, { method: "PATCH", body: JSON.stringify({ send_result_rows_to_llm: sendResultRowsToLlm }) }),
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
  updateUserRole: (userId, role) =>
    request(`/users/${userId}/role`, { method: "PATCH", body: JSON.stringify({ role }) }),
  updateUserStatus: (userId, isActive) =>
    request(`/users/${userId}/status`, { method: "PATCH", body: JSON.stringify({ is_active: isActive }) }),
  createUser: (data) => request("/users", { method: "POST", body: JSON.stringify(data) }),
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
  deleteSession: (sessionId) => request(`/chat/sessions/${sessionId}`, { method: "DELETE" }),
  sendQuery: (payload) =>
    request("/chat/query", { method: "POST", body: JSON.stringify(payload) }),
  getHistory: (sessionId) => request(`/chat/history/${sessionId}`),
  submitFeedback: (queryLogId, feedback, correctedSql) =>
    request(`/chat/feedback/${queryLogId}`, { method: "POST", body: JSON.stringify({ feedback, corrected_sql: correctedSql }) }),

  // Learning Store — consolidated feedback signal for future prompt/glossary improvements
  getLearningStats: (connectionId) => request(`/learning-store/stats${connectionId ? `?connection_id=${connectionId}` : ""}`),
  getNegativeExamples: (connectionId) => request(`/learning-store/negative${connectionId ? `?connection_id=${connectionId}` : ""}`),
  getPositiveExamples: (connectionId) => request(`/learning-store/positive${connectionId ? `?connection_id=${connectionId}` : ""}`),
  exportLearningData: (connectionId) => request(`/learning-store/export${connectionId ? `?connection_id=${connectionId}` : ""}`),

  // Admin
  getAuditLog: (organizationId, page, pageSize) => {
    const params = new URLSearchParams();
    if (organizationId != null) params.set("organization_id", organizationId);
    if (page != null) params.set("page", page);
    if (pageSize != null) params.set("page_size", pageSize);
    const qs = params.toString();
    return request(`/audit-log${qs ? `?${qs}` : ""}`);
  },
  // super_admin-only: raw per-LLM-call capture (prompts/responses) for one query
  getLlmCalls: (queryLogId) => request(`/audit-log/${queryLogId}/llm-calls`),
  getCaptureAllLlmCalls: () => request("/settings/capture-all-llm-calls"),
  setCaptureAllLlmCalls: (enabled) =>
    request("/settings/capture-all-llm-calls", { method: "PATCH", body: JSON.stringify({ enabled }) }),
  getWhatsAppMappings: () => request("/admin/whatsapp-mappings"),
  createWhatsAppMapping: (data) => request("/admin/whatsapp-mappings", { method: "POST", body: JSON.stringify(data) }),
  deleteWhatsAppMapping: (sender) => request(`/admin/whatsapp-mappings/${encodeURIComponent(sender)}`, { method: "DELETE" }),
  clearCache: (connectionId) =>
    request(`/settings/clear-cache${connectionId ? `?connection_id=${connectionId}` : ""}`, { method: "POST" }),

  // SQL-generation system prompt (admin-editable, DB-backed)
  getSqlPrompt: () => request("/settings/sql-prompt"),
  updateSqlPrompt: (prompt) =>
    request("/settings/sql-prompt", { method: "PATCH", body: JSON.stringify({ prompt }) }),
  resetSqlPrompt: () => request("/settings/sql-prompt/reset", { method: "POST" }),

  // Business glossary (domain term -> table/column mapping, per connection)
  listGlossaryTerms: (connectionId) => request(`/glossary/${connectionId}`),
  addGlossaryTerm: (data) => request("/glossary", { method: "POST", body: JSON.stringify(data) }),
  updateGlossaryTerm: (id, data) => request(`/glossary/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
  deleteGlossaryTerm: (id) => request(`/glossary/${id}`, { method: "DELETE" }),
  generateGlossary: (connectionId) => request(`/connections/${connectionId}/generate-glossary`, { method: "POST" }),
  reviewGlossaryTerm: (id, status) => request(`/glossary/${id}/review`, { method: "PATCH", body: JSON.stringify({ status }) }),

  // Business metrics / KPI layer (canonical name -> SQL formula, per connection)
  listMetrics: (connectionId) => request(`/metrics/${connectionId}`),
  addMetric: (data) => request("/metrics", { method: "POST", body: JSON.stringify(data) }),
  updateMetric: (id, data) => request(`/metrics/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
  reviewMetric: (id, status) => request(`/metrics/${id}/review`, { method: "PATCH", body: JSON.stringify({ status }) }),
  deleteMetric: (id) => request(`/metrics/${id}`, { method: "DELETE" }),

  // Relationship analyzer (naming-convention join detection, admin-reviewed)
  analyzeRelationships: (connectionId) => request(`/connections/${connectionId}/analyze-relationships`, { method: "POST" }),
  listRelationships: (connectionId) => request(`/connections/${connectionId}/relationships`),
  reviewRelationship: (id, status) => request(`/relationships/${id}`, { method: "PATCH", body: JSON.stringify({ status }) }),

  // Semantic layer — table-level business-purpose descriptions
  generateTableDescriptions: (connectionId) => request(`/connections/${connectionId}/generate-table-descriptions`, { method: "POST" }),
  listTableDescriptions: (connectionId) => request(`/connections/${connectionId}/table-descriptions`),
  reviewTableDescription: (id, status, description) =>
    request(`/table-descriptions/${id}`, { method: "PATCH", body: JSON.stringify({ status, description }) }),

  // Schema Profiler — null%, distinct values, lookup-table detection
  profileSchema: (connectionId, includeSampleValues) =>
    request(`/connections/${connectionId}/profile-schema`, { method: "POST", body: JSON.stringify({ include_sample_values: includeSampleValues }) }),
  getSchemaProfile: (connectionId) => request(`/connections/${connectionId}/schema-profile`),

  // Dashboards (private, per-user saved result tiles — charts Phase 2)
  listDashboards: () => request("/dashboards"),
  createDashboard: (name) => request("/dashboards", { method: "POST", body: JSON.stringify({ name }) }),
  getDashboard: (id) => request(`/dashboards/${id}`),
  deleteDashboard: (id) => request(`/dashboards/${id}`, { method: "DELETE" }),
  addTile: (dashboardId, { title, columns, rows, visualization, query_log_id }) =>
    request(`/dashboards/${dashboardId}/tiles`, { method: "POST", body: JSON.stringify({ title, columns, rows, visualization, query_log_id }) }),
  deleteTile: (dashboardId, tileId) => request(`/dashboards/${dashboardId}/tiles/${tileId}`, { method: "DELETE" }),
  refreshTile: (dashboardId, tileId) => request(`/dashboards/${dashboardId}/tiles/${tileId}/refresh`, { method: "POST" }),
  updateTileQuestion: (dashboardId, tileId, question) =>
    request(`/dashboards/${dashboardId}/tiles/${tileId}/question`, { method: "PATCH", body: JSON.stringify({ question }) }),

  // Scheduled reports (owner-scoped recurring email/WhatsApp delivery)
  listScheduledReports: () => request("/scheduled-reports"),
  createScheduledReport: (data) => request("/scheduled-reports", { method: "POST", body: JSON.stringify(data) }),
  updateScheduledReport: (id, data) => request(`/scheduled-reports/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
  deleteScheduledReport: (id) => request(`/scheduled-reports/${id}`, { method: "DELETE" }),
  runScheduledReportNow: (id) => request(`/scheduled-reports/${id}/run-now`, { method: "POST" }),

  // Organizations (super_admin only) — multi-tenant company management
  listOrganizations: () => request("/organizations"),
  createOrganization: (data) => request("/organizations", { method: "POST", body: JSON.stringify(data) }),
  updateOrganization: (id, data) => request(`/organizations/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
  createOrgAdmin: (orgId, data) => request(`/organizations/${orgId}/admin`, { method: "POST", body: JSON.stringify(data) }),
  deleteOrganization: (id) => request(`/organizations/${id}`, { method: "DELETE" }),
};
