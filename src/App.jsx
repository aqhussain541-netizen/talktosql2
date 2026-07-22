import React, { useState, useEffect } from "react";
import { Database, ChevronDown, ChevronRight, Table2, Lock, Send, Download, BarChart3, LineChart, PieChart, Table as TableIcon, Circle, CheckCircle2, Plus, MessageSquare, ShieldCheck, Cpu, SlidersHorizontal, FileClock, Trash2, Loader2, AlertCircle, Users, Pencil, ThumbsUp, ThumbsDown, Menu, X, Mic, KeyRound, LogOut, LayoutDashboard, RefreshCw, Clock, Sparkles } from "lucide-react";
import { api, getToken, setToken, getStoredUser, setStoredUser, API_BASE } from "./api";

const palette = {
  bg: "#0F1419",
  surface: "#171D26",
  surfaceAlt: "#1C232E",
  border: "#2A323D",
  textPrimary: "#E8EAED",
  textSecondary: "#8A94A6",
  amber: "#E8A33D",
  teal: "#4FB286",
  danger: "#D96C6C",
};

// Admin tier is `user.role` (super_admin/org_admin/member) — separate from
// `user.group`, which is an access-role label (hr/finance/etc.), not an
// admin check. Centralized here instead of repeating the OR-check inline at
// every call site.
function isOrgAdminUser(user) {
  return user?.role === "org_admin" || user?.role === "super_admin";
}
function isSuperAdminUser(user) {
  return user?.role === "super_admin";
}

// Tracks whether the viewport is phone-sized. Everything here is inline-styled
// (no CSS media queries), so components branch on this to switch to a
// mobile-friendly layout — collapsing the fixed side panels, single-column
// forms, tighter padding, etc.
function useIsMobile(breakpoint = 768) {
  const query = `(max-width: ${breakpoint}px)`;
  const [isMobile, setIsMobile] = useState(
    typeof window !== "undefined" && window.matchMedia
      ? window.matchMedia(query).matches
      : false
  );
  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mq = window.matchMedia(query);
    const handler = (e) => setIsMobile(e.matches);
    mq.addEventListener ? mq.addEventListener("change", handler) : mq.addListener(handler);
    return () => (mq.removeEventListener ? mq.removeEventListener("change", handler) : mq.removeListener(handler));
  }, [query]);
  return isMobile;
}

const models = [
  { id: "grok", name: "Grok", provider: "Grok", providerKey: "grok", cost: "$" },
  { id: "openai", name: "OpenAI", provider: "OpenAI", providerKey: "openai", cost: "$$" },
  { id: "claude", name: "Claude", provider: "Claude", providerKey: "claude", cost: "$$" },
  { id: "gemini", name: "Gemini", provider: "Gemini", providerKey: "gemini", cost: "$$" },
  { id: "openrouter", name: "OpenRouter", provider: "OpenRouter", providerKey: "openrouter", cost: "$$" },
  { id: "groq", name: "Groq", provider: "Groq", providerKey: "groq", cost: "$" },
];

// Used whenever the backend doesn't return an LLM-generated `summary` — either
// this connection has send_result_rows_to_llm turned off (see PRIVACY.md: the
// backend deliberately never sends result rows to the LLM in that case, so it
// can't ask it for a summary either), or a real summarization failure. Either
// way, this is computed entirely from data already in the browser — nothing
// about the result set is sent anywhere for this.
// Speech-to-text via the browser's built-in Web Speech API — no backend, no
// external service, nothing about the audio leaves the device to us. Returns
// null (renders nothing) when the browser doesn't support it, so it degrades
// cleanly on browsers that lack it (e.g. Firefox today).
function VoiceButton({ onTranscript, disabled }) {
  const [listening, setListening] = useState(false);
  const recognitionRef = React.useRef(null);
  const SpeechRecognition = typeof window !== "undefined" && (window.SpeechRecognition || window.webkitSpeechRecognition);

  useEffect(() => () => { try { recognitionRef.current?.stop(); } catch {} }, []);

  if (!SpeechRecognition) return null;

  const toggle = () => {
    if (disabled) return;
    if (listening) {
      try { recognitionRef.current?.stop(); } catch {}
      return;
    }
    const rec = new SpeechRecognition();
    const preferredLang = typeof navigator !== "undefined" && navigator.language ? navigator.language : "en-IN";
    const speechLang = preferredLang.startsWith("hi")
      ? "hi-IN"
      : preferredLang.startsWith("ur")
        ? "ur-PK"
        : preferredLang.startsWith("ar")
          ? "ar-SA"
          : preferredLang.startsWith("en")
            ? "en-IN"
            : preferredLang;
    rec.lang = speechLang;
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    rec.onresult = (e) => {
      const text = Array.from(e.results).map((r) => r[0].transcript).join(" ").trim();
      if (text) onTranscript(text);
    };
    rec.onend = () => setListening(false);
    rec.onerror = () => setListening(false);
    recognitionRef.current = rec;
    setListening(true);
    try { rec.start(); } catch { setListening(false); }
  };

  return (
    <Mic
      data-testid="voice-button"
      size={16}
      color={listening ? palette.danger : palette.textSecondary}
      title={listening ? "Listening... (tap to stop)" : "Ask by voice"}
      onClick={toggle}
      style={{ position: "absolute", right: 40, top: 12, cursor: disabled ? "not-allowed" : "pointer", opacity: disabled ? 0.4 : 1 }}
    />
  );
}

function summarizeResultClientSide(columns, rows) {
  if (!columns || columns.length === 0) return `${rows?.length ?? 0} row(s) returned.`;
  return `${rows.length} row(s) returned across ${columns.length} column(s): ${columns.join(", ")}.`;
}

function csvEscape(value) {
  const s = value === null || value === undefined ? "" : String(value);
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function downloadResultAsCsv(columns, rows) {
  const lines = [columns.map(csvEscape).join(",")];
  for (const row of rows) lines.push(row.map(csvEscape).join(","));
  const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `query-result-${Date.now()}.csv`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

function SqlBlock({ sql }) {
  const [openSql, setOpenSql] = useState(false);
  return (
    <div style={{ marginTop: 8, border: `1px solid ${palette.border}`, borderRadius: 8, overflow: "hidden" }}>
      <div
        onClick={() => setOpenSql(!openSql)}
        style={{ display: "flex", alignItems: "center", gap: 6, padding: "7px 10px", background: palette.surfaceAlt, cursor: "pointer", fontSize: 11.5, color: palette.textSecondary }}
      >
        {openSql ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        <span style={{ fontFamily: "'JetBrains Mono', monospace" }}>generated SQL</span>
      </div>
      {openSql && (
        <pre style={{ margin: 0, padding: "12px 14px", fontFamily: "'JetBrains Mono', monospace", fontSize: 12, color: palette.amber, background: "#10141B", overflowX: "auto", lineHeight: 1.6, whiteSpace: "pre-wrap" }}>
          {sql}
        </pre>
      )}
    </div>
  );
}

function KpiCard({ label, value }) {
  return (
    <div style={{ padding: "16px 20px", background: palette.surfaceAlt, borderRadius: 8, border: `1px solid ${palette.border}`, minWidth: 120 }}>
      <div style={{ fontSize: 10.5, color: palette.textSecondary, marginBottom: 4, textTransform: "uppercase", letterSpacing: 0.4 }}>{label}</div>
      <div style={{ fontSize: 22, color: palette.amber, fontWeight: 600 }}>{value}</div>
    </div>
  );
}

// --- Chart primitives (dependency-free, theme-aware SVG) ---------------------
// All three take parallel `labels`/`values` arrays, coerce values with Number(),
// guard NaN, and render nothing for empty/degenerate input. They use a viewBox
// with width:100% so they scale responsively.

const CHART_SLICE_COLORS = [palette.amber, palette.teal, "#E8C07D", "#7FCBA9", "#C98A3D", "#3A8E6A"];

function _truncateLabel(v, max = 10) {
  const s = v == null ? "" : String(v);
  return s.length > max ? s.slice(0, max - 1) + "…" : s;
}

function BarChartSvg({ labels, values }) {
  const nums = values.map((v) => Number(v));
  const pts = labels.map((l, i) => ({ label: l, value: nums[i] })).filter((p) => !Number.isNaN(p.value));
  if (pts.length === 0) return null;

  const W = 640, H = 260, padL = 8, padR = 8, padTop = 16, padBottom = 34;
  const plotW = W - padL - padR, plotH = H - padTop - padBottom;
  const maxV = Math.max(0, ...pts.map((p) => p.value));
  const minV = Math.min(0, ...pts.map((p) => p.value));
  const range = maxV - minV || 1;
  const zeroY = padTop + (maxV / range) * plotH;
  const bandW = plotW / pts.length;
  const barW = Math.max(2, bandW * 0.6);

  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto", display: "block" }} preserveAspectRatio="xMidYMid meet">
      <line x1={padL} y1={zeroY} x2={W - padR} y2={zeroY} stroke={palette.border} strokeWidth="1" />
      {pts.map((p, i) => {
        const cx = padL + bandW * i + bandW / 2;
        const h = (Math.abs(p.value) / range) * plotH;
        const y = p.value >= 0 ? zeroY - h : zeroY;
        return (
          <g key={i}>
            <rect x={cx - barW / 2} y={y} width={barW} height={Math.max(0, h)} fill={palette.amber} rx="2" />
            <text x={cx} y={H - padBottom + 14} textAnchor="middle" fontSize="11" fill={palette.textSecondary}>{_truncateLabel(p.label)}</text>
          </g>
        );
      })}
    </svg>
  );
}

function LineChartSvg({ labels, values }) {
  const nums = values.map((v) => Number(v));
  let pts = labels.map((l, i) => ({ label: l, value: nums[i] })).filter((p) => !Number.isNaN(p.value));
  if (pts.length === 0) return null;
  // Sort defensively by x. Prefer Date parsing when it succeeds for every point,
  // otherwise leave the natural order untouched.
  const parsed = pts.map((p) => Date.parse(p.label));
  if (parsed.every((t) => !Number.isNaN(t))) {
    pts = pts.map((p, i) => ({ ...p, _t: parsed[i] })).sort((a, b) => a._t - b._t);
  }

  const W = 640, H = 260, padL = 8, padR = 8, padTop = 16, padBottom = 34;
  const plotW = W - padL - padR, plotH = H - padTop - padBottom;
  const maxV = Math.max(...pts.map((p) => p.value));
  const minV = Math.min(...pts.map((p) => p.value));
  const range = maxV - minV || 1;
  const xAt = (i) => (pts.length === 1 ? padL + plotW / 2 : padL + (plotW * i) / (pts.length - 1));
  const yAt = (v) => padTop + (1 - (v - minV) / range) * plotH;
  const gridN = 4;

  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto", display: "block" }} preserveAspectRatio="xMidYMid meet">
      {Array.from({ length: gridN + 1 }).map((_, g) => {
        const y = padTop + (plotH * g) / gridN;
        return <line key={g} x1={padL} y1={y} x2={W - padR} y2={y} stroke={palette.border} strokeWidth="0.5" opacity="0.5" />;
      })}
      <polyline fill="none" stroke={palette.amber} strokeWidth="2" points={pts.map((p, i) => `${xAt(i)},${yAt(p.value)}`).join(" ")} />
      {pts.map((p, i) => (
        <g key={i}>
          <circle cx={xAt(i)} cy={yAt(p.value)} r="3" fill={palette.amber} />
          <text x={xAt(i)} y={H - padBottom + 14} textAnchor="middle" fontSize="11" fill={palette.textSecondary}>{_truncateLabel(p.label)}</text>
        </g>
      ))}
    </svg>
  );
}

function PieChartSvg({ labels, values }) {
  const nums = values.map((v) => Number(v));
  const pts = labels.map((l, i) => ({ label: l, value: nums[i] })).filter((p) => !Number.isNaN(p.value) && p.value > 0);
  const total = pts.reduce((s, p) => s + p.value, 0);
  if (pts.length === 0 || total <= 0) return null;

  const size = 220, r = 100, cx = size / 2, cy = size / 2;
  let angle = -Math.PI / 2; // start at top
  const slices = pts.map((p, i) => {
    const frac = p.value / total;
    const start = angle;
    const end = angle + frac * 2 * Math.PI;
    angle = end;
    const x1 = cx + r * Math.cos(start), y1 = cy + r * Math.sin(start);
    const x2 = cx + r * Math.cos(end), y2 = cy + r * Math.sin(end);
    const largeArc = end - start > Math.PI ? 1 : 0;
    // A single full-circle slice can't be drawn as an arc (start==end) — draw a plain circle.
    const d = pts.length === 1
      ? null
      : `M ${cx} ${cy} L ${x1} ${y1} A ${r} ${r} 0 ${largeArc} 1 ${x2} ${y2} Z`;
    return { ...p, d, color: CHART_SLICE_COLORS[i % CHART_SLICE_COLORS.length], frac };
  });

  return (
    <div style={{ display: "flex", alignItems: "center", gap: 18, flexWrap: "wrap" }}>
      <svg viewBox={`0 0 ${size} ${size}`} style={{ width: 200, maxWidth: "100%", height: "auto" }}>
        {slices.length === 1 ? (
          <circle cx={cx} cy={cy} r={r} fill={slices[0].color} />
        ) : (
          slices.map((s, i) => <path key={i} d={s.d} fill={s.color} stroke={palette.bg} strokeWidth="1" />)
        )}
      </svg>
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        {slices.map((s, i) => (
          <div key={i} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, color: palette.textPrimary }}>
            <span style={{ width: 12, height: 12, borderRadius: 2, background: s.color, flexShrink: 0 }} />
            <span style={{ color: palette.textSecondary }}>{_truncateLabel(s.label, 18)}</span>
            <span>{Math.round(s.frac * 100)}%</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function ResultTable({ columns, rows, visualization }) {
  const vizType = visualization?.type;

  // KPI / KPI-group: a single row of headline numbers — no table/chart toggle needed.
  if (vizType === "kpi" && rows.length === 1) {
    return (
      <div style={{ marginTop: 10, display: "flex" }}>
        <KpiCard label={columns[0]} value={rows[0][0]} />
      </div>
    );
  }
  if (vizType === "kpi_group" && rows.length === 1) {
    return (
      <div style={{ marginTop: 10, display: "flex", gap: 10, flexWrap: "wrap" }}>
        {columns.map((col, i) => <KpiCard key={col} label={col} value={rows[0][i]} />)}
      </div>
    );
  }

  return <ResultTableView columns={columns} rows={rows} visualization={visualization} />;
}

function ResultTableView({ columns, rows, visualization }) {
  const chartType = visualization?.type;
  const xIdx = visualization?.x_index;
  const yIdx = visualization?.y_index;

  const labels = (xIdx != null && yIdx != null) ? rows.map((r) => r[xIdx]) : [];
  const values = (xIdx != null && yIdx != null) ? rows.map((r) => Number(r[yIdx])) : [];
  const hasChartData = values.length > 0 && values.some((v) => !Number.isNaN(v));
  const chartable = ["bar", "line", "pie"].includes(chartType) && xIdx != null && yIdx != null && hasChartData;

  const [view, setView] = useState(chartable ? "chart" : "table");
  const effectiveView = chartable ? view : "table";

  const ToggleIcon = chartType === "line" ? LineChart : chartType === "pie" ? PieChart : BarChart3;

  const exportCsv = () => {
    const csv = [columns.join(","), ...rows.map((r) => r.join(","))].join("\n");
    const blob = new Blob([csv], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "result.csv";
    a.click();
  };

  return (
    <div style={{ marginTop: 10, border: `1px solid ${palette.border}`, borderRadius: 8, overflow: "hidden" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "6px 10px", background: palette.surfaceAlt, borderBottom: `1px solid ${palette.border}` }}>
        <div style={{ display: "flex", gap: 4 }}>
          {chartable && (
            <>
              <button data-testid="table-toggle" onClick={() => setView("table")} style={{ background: effectiveView === "table" ? palette.border : "transparent", border: "none", borderRadius: 4, padding: 5, cursor: "pointer" }}>
                <TableIcon size={13} color={palette.textPrimary} />
              </button>
              <button data-testid="chart-toggle" onClick={() => setView("chart")} style={{ background: effectiveView === "chart" ? palette.border : "transparent", border: "none", borderRadius: 4, padding: 5, cursor: "pointer" }}>
                <ToggleIcon size={13} color={palette.textPrimary} />
              </button>
            </>
          )}
        </div>
        <Download size={13} color={palette.textSecondary} style={{ cursor: "pointer" }} onClick={exportCsv} />
      </div>

      {effectiveView === "table" ? (
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
            <thead>
              <tr>
                {columns.map((h) => (
                  <th key={h} style={{ textAlign: "left", padding: "8px 12px", color: palette.textSecondary, fontWeight: 500, borderBottom: `1px solid ${palette.border}`, whiteSpace: "nowrap" }}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i}>
                  {r.map((c, j) => (
                    <td key={j} style={{ padding: "8px 12px", color: palette.textPrimary, borderBottom: i < rows.length - 1 ? `1px solid ${palette.border}` : "none", whiteSpace: "nowrap" }}>
                      {c}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div data-testid="result-chart" style={{ padding: "16px 14px" }}>
          {chartType === "line" ? (
            <LineChartSvg labels={labels} values={values} />
          ) : chartType === "pie" ? (
            <PieChartSvg labels={labels} values={values} />
          ) : (
            <BarChartSvg labels={labels} values={values} />
          )}
        </div>
      )}
    </div>
  );
}

function FeedbackButtons({ queryLogId }) {
  const [given, setGiven] = useState(null);
  const [showCorrection, setShowCorrection] = useState(false);
  const [correctedSql, setCorrectedSql] = useState("");
  const [saved, setSaved] = useState(false);

  if (!queryLogId) return null;

  const send = async (feedback, sql) => {
    setGiven(feedback);
    try {
      await api.submitFeedback(queryLogId, feedback, sql);
      setSaved(true);
      setShowCorrection(false);
    } catch {
      setGiven(null);
    }
  };

  if (saved) {
    return <div style={{ fontSize: 10.5, color: palette.textSecondary, marginTop: 6 }}>Thanks for the feedback!</div>;
  }

  return (
    <div style={{ marginTop: 6 }}>
      <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
        <button
          onClick={() => send("up")}
          style={{ background: "none", border: "none", cursor: "pointer", opacity: given === "up" ? 1 : 0.5, padding: 2 }}
          title="Correct"
        >
          <ThumbsUp size={13} color={palette.teal} />
        </button>
        <button
          onClick={() => setShowCorrection(true)}
          style={{ background: "none", border: "none", cursor: "pointer", opacity: given === "down" ? 1 : 0.5, padding: 2 }}
          title="Wrong"
        >
          <ThumbsDown size={13} color={palette.danger} />
        </button>
      </div>
      {showCorrection && (
        <div style={{ marginTop: 6, display: "flex", gap: 6 }}>
          <input
            value={correctedSql}
            onChange={(e) => setCorrectedSql(e.target.value)}
            placeholder="Optional: what should the SQL have been?"
            style={{ flex: 1, background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "5px 8px", color: palette.textPrimary, fontSize: 11 }}
          />
          <PillButton tone="danger" onClick={() => send("down", correctedSql || null)}>Submit</PillButton>
        </div>
      )}
    </div>
  );
}

function SaveToDashboard({ msg }) {
  const [open, setOpen] = useState(false);
  const [dashboards, setDashboards] = useState([]);
  const [selectedId, setSelectedId] = useState("");
  const [newName, setNewName] = useState("");
  const [title, setTitle] = useState((msg.question || msg.text || "Saved result").slice(0, 120));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [savedNote, setSavedNote] = useState("");

  async function openPopover() {
    setError("");
    setSavedNote("");
    setOpen(true);
    try {
      const list = await api.listDashboards();
      setDashboards(list);
      if (list.length > 0) setSelectedId(String(list[0].id));
    } catch (e) {
      setError(e.message);
    }
  }

  async function save() {
    setError("");
    setSaving(true);
    try {
      let dashboardId = selectedId ? Number(selectedId) : null;
      if (!dashboardId) {
        if (!newName.trim()) {
          setError("Pick a dashboard or enter a name.");
          setSaving(false);
          return;
        }
        const created = await api.createDashboard(newName.trim());
        dashboardId = created.id;
      }
      await api.addTile(dashboardId, {
        title: title.trim() || "Saved result",
        columns: msg.columns,
        rows: msg.rows,
        visualization: msg.visualization || null,
        // Server-side capture of the RAW query for a refreshable tile — the client
        // only passes the query_log_id, never any SQL (which it never sees raw).
        query_log_id: msg.queryLogId,
      });
      setSavedNote("Saved to dashboard.");
      setOpen(false);
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div style={{ display: "inline-block", position: "relative", marginLeft: 12 }}>
      <span
        data-testid="save-to-dashboard-button"
        onClick={openPopover}
        style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 11, color: palette.textSecondary, cursor: "pointer" }}
      >
        <LayoutDashboard size={12} /> Save to dashboard
      </span>
      {savedNote && <span style={{ marginLeft: 8, fontSize: 10.5, color: palette.teal }}>{savedNote}</span>}
      {open && (
        <div style={{ position: "absolute", zIndex: 50, top: 20, left: 0, width: 260, background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, boxShadow: "0 6px 24px rgba(0,0,0,0.5)" }}>
          <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 4 }}>Tile title</div>
          <input
            data-testid="save-to-dashboard-title"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            style={{ width: "100%", boxSizing: "border-box", background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "6px 8px", color: palette.textPrimary, fontSize: 12, marginBottom: 10 }}
          />
          {dashboards.length > 0 && (
            <>
              <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 4 }}>Add to dashboard</div>
              <select
                data-testid="save-to-dashboard-select"
                value={selectedId}
                onChange={(e) => setSelectedId(e.target.value)}
                style={{ width: "100%", boxSizing: "border-box", background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "6px 8px", color: palette.textPrimary, fontSize: 12, marginBottom: 8 }}
              >
                {dashboards.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                <option value="">+ New dashboard…</option>
              </select>
            </>
          )}
          {(!selectedId || dashboards.length === 0) && (
            <input
              data-testid="save-to-dashboard-newname"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="New dashboard name"
              style={{ width: "100%", boxSizing: "border-box", background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "6px 8px", color: palette.textPrimary, fontSize: 12, marginBottom: 8 }}
            />
          )}
          {error && <div style={{ fontSize: 10.5, color: palette.danger, marginBottom: 8 }}>{error}</div>}
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <button onClick={() => setOpen(false)} style={{ background: "transparent", border: `1px solid ${palette.border}`, borderRadius: 6, padding: "5px 10px", color: palette.textSecondary, fontSize: 11.5, cursor: "pointer" }}>Cancel</button>
            <button data-testid="save-to-dashboard-confirm" disabled={saving} onClick={save} style={{ background: palette.amber, border: "none", borderRadius: 6, padding: "5px 10px", color: palette.bg, fontSize: 11.5, fontWeight: 600, cursor: "pointer" }}>{saving ? "Saving…" : "Save"}</button>
          </div>
        </div>
      )}
    </div>
  );
}

function ChatMessage({ msg, showSql }) {
  if (msg.role === "user") {
    return (
      <div style={{ display: "flex", justifyContent: "flex-end", marginBottom: 14 }}>
        <div style={{ maxWidth: "70%", background: palette.surfaceAlt, color: palette.textPrimary, padding: "9px 13px", borderRadius: "10px 10px 2px 10px", fontSize: 13.5 }}>
          {msg.text}
        </div>
      </div>
    );
  }
  if (msg.role === "guard") {
    return (
      <div style={{ display: "flex", justifyContent: "flex-start", marginBottom: 14 }}>
        <div style={{ maxWidth: "75%", border: `1px solid ${palette.amber}55`, background: "#E8A33D14", color: palette.amber, padding: "9px 13px", borderRadius: 10, fontSize: 12.5, display: "flex", gap: 8, alignItems: "flex-start" }}>
          <ShieldCheck size={15} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>{msg.text}</span>
        </div>
      </div>
    );
  }
  if (msg.role === "error") {
    return (
      <div style={{ display: "flex", justifyContent: "flex-start", marginBottom: 14 }}>
        <div style={{ maxWidth: "75%", border: `1px solid ${palette.danger}55`, background: "#D96C6C14", color: palette.danger, padding: "9px 13px", borderRadius: 10, fontSize: 12.5, display: "flex", gap: 8, alignItems: "flex-start" }}>
          <AlertCircle size={15} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>{msg.text}</span>
        </div>
      </div>
    );
  }
  return (
    <div style={{ display: "flex", justifyContent: "flex-start", marginBottom: 20 }}>
      <div style={{ maxWidth: "82%" }}>
        <div style={{ color: palette.textPrimary, fontSize: 13.5, lineHeight: 1.5 }}>{msg.text}</div>
        {showSql && msg.sql && <SqlBlock sql={msg.sql} />}
        {msg.columns && <ResultTable columns={msg.columns} rows={msg.rows} visualization={msg.visualization} />}
        {msg.fromCache && <div style={{ fontSize: 10, color: palette.textSecondary, marginTop: 4 }}>from cache</div>}
        {msg.columns && msg.rows && (
          <div
            data-testid="export-csv-button"
            onClick={() => downloadResultAsCsv(msg.columns, msg.rows)}
            style={{ display: "inline-flex", alignItems: "center", gap: 5, marginTop: 8, fontSize: 11, color: palette.textSecondary, cursor: "pointer" }}
          >
            <Download size={12} /> Download CSV
          </div>
        )}
        {msg.columns && msg.rows && <SaveToDashboard msg={msg} />}
        <FeedbackButtons queryLogId={msg.queryLogId} />
      </div>
    </div>
  );
}

function Sidebar({ schema, connectionName, sessions, activeSessionId, onSelectSession, onNewChat, onDeleteSession, isAdmin, isMobile, onClose }) {
  const [open, setOpen] = useState(true);
  const tables = schema ? Object.entries(schema) : [];

  // On phones this renders as a slide-over drawer above the content (positioned
  // just right of the 56px nav rail) instead of a permanent flex column.
  const rootStyle = isMobile
    ? { position: "fixed", top: 0, left: 56, bottom: 0, width: "min(280px, calc(100vw - 56px))", zIndex: 40, background: palette.surface, borderRight: `1px solid ${palette.border}`, display: "flex", flexDirection: "column", boxShadow: "0 0 30px rgba(0,0,0,0.5)" }
    : { width: 240, background: palette.surface, borderRight: `1px solid ${palette.border}`, display: "flex", flexDirection: "column", flexShrink: 0 };

  return (
    <div style={rootStyle}>
      {isMobile && (
        <div onClick={onClose} style={{ display: "flex", alignItems: "center", justifyContent: "flex-end", padding: "8px 10px", color: palette.textSecondary, cursor: "pointer" }}>
          <X size={18} />
        </div>
      )}
      <div style={{ padding: "16px 16px 12px", borderBottom: `1px solid ${palette.border}` }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, fontFamily: "'JetBrains Mono', monospace", fontSize: 15, color: palette.textPrimary, fontWeight: 600 }}>
          <Database size={16} color={palette.amber} />
          queryfloor
        </div>
      </div>

      <div style={{ padding: 12 }}>
        <div
          onClick={onNewChat}
          style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, color: palette.amber, cursor: "pointer", border: `1px solid ${palette.amber}55`, borderRadius: 6, padding: "7px 10px" }}
        >
          <Plus size={13} /> New chat
        </div>
      </div>

      <div style={{ padding: "0 12px", flex: isAdmin ? "0 0 auto" : 1, maxHeight: isAdmin ? "35%" : "none", overflowY: "auto" }}>
        <div style={{ fontSize: 10.5, color: palette.textSecondary, marginBottom: 6, letterSpacing: 0.4 }}>RECENT</div>
        {sessions.length === 0 && <div style={{ fontSize: 11, color: palette.textSecondary }}>No past chats yet.</div>}
        {sessions.map((s) => (
          <div
            key={s.id}
            onClick={() => onSelectSession(s.id)}
            style={{
              fontSize: 12, padding: "6px 8px", borderRadius: 6, cursor: "pointer", marginBottom: 2,
              color: s.id === activeSessionId ? palette.textPrimary : palette.textSecondary,
              background: s.id === activeSessionId ? palette.surfaceAlt : "transparent",
              display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6,
            }}
          >
            <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{s.title}</span>
            <button
              onClick={(e) => {
                e.stopPropagation();
                onDeleteSession(s.id);
              }}
              title="Delete chat"
              style={{ background: "transparent", border: "none", padding: 2, cursor: "pointer", opacity: 0.65, flexShrink: 0 }}
            >
              <Trash2 size={12} color={palette.textSecondary} />
            </button>
          </div>
        ))}
      </div>

      {isAdmin && (
        <div style={{ padding: 12, flex: 1, overflowY: "auto", borderTop: `1px solid ${palette.border}` }}>
          <div
            onClick={() => setOpen(!open)}
            style={{ display: "flex", alignItems: "center", justifyContent: "space-between", cursor: "pointer", fontSize: 11.5, color: palette.textSecondary, marginBottom: open ? 8 : 0 }}
          >
            <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <Table2 size={13} /> SCHEMA {connectionName ? `· ${connectionName}` : ""}
            </span>
            {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          </div>
          {open && (
            <div style={{ fontSize: 11.5 }}>
              {tables.length === 0 && <div style={{ color: palette.textSecondary, fontSize: 11 }}>No connection selected.</div>}
              {tables.map(([tableName, meta]) => (
                <div key={tableName} style={{ marginBottom: 6 }}>
                  <div style={{ color: palette.textPrimary, fontFamily: "'JetBrains Mono', monospace" }}>{tableName}</div>
                  <div style={{ color: palette.textSecondary, paddingLeft: 10, lineHeight: 1.6 }}>
                    {meta.columns.map((c) => (
                      <div key={c.name}>{c.name}</div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function TopBar({ model, setModel, connections, activeConnectionId, setActiveConnectionId, user, onLogout, showMenuButton, onMenuClick, isMobile }) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [connMenuOpen, setConnMenuOpen] = useState(false);
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const [showChangePassword, setShowChangePassword] = useState(false);
  const [pwForm, setPwForm] = useState({ current_password: "", new_password: "" });
  const [pwSaving, setPwSaving] = useState(false);
  const [pwMessage, setPwMessage] = useState(null);
  const active = connections.find((c) => c.id === activeConnectionId);

  const submitPasswordChange = async () => {
    setPwSaving(true);
    setPwMessage(null);
    try {
      await api.changePassword(pwForm);
      setPwMessage({ type: "success", text: "Password change ho gaya." });
      setPwForm({ current_password: "", new_password: "" });
      setTimeout(() => { setShowChangePassword(false); setPwMessage(null); }, 1200);
    } catch (e) {
      setPwMessage({ type: "error", text: e.message });
    } finally {
      setPwSaving(false);
    }
  };

  return (
    <div style={{ height: 52, borderBottom: `1px solid ${palette.border}`, display: "flex", alignItems: "center", justifyContent: "space-between", padding: isMobile ? "0 10px" : "0 16px", flexShrink: 0, background: palette.bg, gap: 8 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, position: "relative", minWidth: 0, flex: 1 }}>
        {showMenuButton && (
          <div data-testid="sidebar-toggle" onClick={onMenuClick} style={{ display: "flex", alignItems: "center", cursor: "pointer", color: palette.textSecondary, flexShrink: 0 }}>
            <Menu size={18} />
          </div>
        )}
        <div style={{ position: "relative", minWidth: 0 }}>
        <div onClick={() => setConnMenuOpen(!connMenuOpen)} style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", minWidth: 0 }}>
          <Circle size={8} fill={active?.status === "connected" ? palette.teal : palette.danger} color={active?.status === "connected" ? palette.teal : palette.danger} style={{ flexShrink: 0 }} />
          <span style={{ fontSize: 12.5, color: palette.textSecondary, maxWidth: isMobile ? "42vw" : 320, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            {active ? `${active.name}${isMobile ? "" : ` (${active.db_type})`}` : connections.length ? "select a connection" : isMobile ? "no connection" : "no connections — add one in Admin"}
          </span>
          <ChevronDown size={12} color={palette.textSecondary} style={{ flexShrink: 0 }} />
        </div>
        {connMenuOpen && (
          <div style={{ position: "absolute", top: 30, left: 0, background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 8, minWidth: 200, zIndex: 10 }}>
            {connections.map((c) => (
              <div key={c.id} onClick={() => { setActiveConnectionId(c.id); setConnMenuOpen(false); }} style={{ padding: "8px 12px", fontSize: 12.5, color: palette.textPrimary, cursor: "pointer", borderBottom: `1px solid ${palette.border}` }}>
                {c.name} <span style={{ color: palette.textSecondary }}>· {c.db_type}</span>
              </div>
            ))}
            {connections.length === 0 && <div style={{ padding: "8px 12px", fontSize: 11.5, color: palette.textSecondary }}>Add a connection in the Admin tab first.</div>}
          </div>
        )}
        </div>
      </div>

      <div style={{ display: "flex", alignItems: "center", gap: isMobile ? 4 : 10, position: "relative", flexShrink: 0 }}>
        <div onClick={() => setMenuOpen(!menuOpen)} style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, color: palette.textPrimary, background: palette.surface, border: `1px solid ${palette.border}`, padding: isMobile ? "6px 8px" : "6px 10px", borderRadius: 6, cursor: "pointer" }}>
          {isMobile ? <Cpu size={14} color={palette.textSecondary} /> : model.name}
          <span style={{ color: palette.amber, fontSize: 10 }}>{model.cost}</span>
          <ChevronDown size={12} />
        </div>
        {menuOpen && (
          <div style={{ position: "absolute", top: 38, right: 0, background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 8, width: 220, zIndex: 10, overflow: "hidden" }}>
            {models.map((m) => (
              <div
                key={m.id}
                onClick={() => { setModel(m); setMenuOpen(false); }}
                style={{ padding: "9px 12px", fontSize: 12.5, cursor: "pointer", borderBottom: `1px solid ${palette.border}`, display: "flex", justifyContent: "space-between" }}
              >
                <div>
                  <div style={{ color: palette.textPrimary }}>{m.name}</div>
                  <div style={{ color: palette.textSecondary, fontSize: 10.5 }}>{m.provider}</div>
                </div>
                <span style={{ color: palette.amber, fontSize: 11 }}>{m.cost}</span>
              </div>
            ))}
          </div>
        )}
      </div>

      <div style={{ position: "relative", flexShrink: 0 }}>
        <div data-testid="user-menu-trigger" onClick={() => setUserMenuOpen(!userMenuOpen)} style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: palette.textSecondary, cursor: "pointer", padding: isMobile ? "6px 4px" : "6px 10px" }}>
          {isMobile ? (
            <span data-testid="user-group-badge" style={{ width: 26, height: 26, borderRadius: "50%", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 11, fontWeight: 600, background: isOrgAdminUser(user) ? `${palette.amber}22` : palette.surfaceAlt, color: isOrgAdminUser(user) ? palette.amber : palette.textSecondary }}>
              {(user?.name || "?").trim().charAt(0).toUpperCase()}
            </span>
          ) : (
            <>{user?.name} <span data-testid="user-group-badge" style={{ fontSize: 10, padding: "2px 6px", borderRadius: 4, background: isOrgAdminUser(user) ? `${palette.amber}22` : palette.surfaceAlt, color: isOrgAdminUser(user) ? palette.amber : palette.textSecondary }}>{user?.group}</span></>
          )}
          <ChevronDown size={11} />
        </div>
        {userMenuOpen && (
          <div style={{ position: "absolute", top: 32, right: 0, background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 8, minWidth: showChangePassword ? 220 : 150, zIndex: 10 }}>
            {!showChangePassword ? (
              <>
                <div
                  data-testid="change-password-button"
                  onClick={() => { setShowChangePassword(true); setPwMessage(null); }}
                  onMouseEnter={(e) => { e.currentTarget.style.background = palette.surfaceAlt; }}
                  onMouseLeave={(e) => { e.currentTarget.style.background = "transparent"; }}
                  style={{ display: "flex", alignItems: "center", gap: 8, padding: "9px 12px", fontSize: 12, color: palette.textPrimary, cursor: "pointer", borderBottom: `1px solid ${palette.border}` }}
                >
                  <KeyRound size={13} color={palette.textSecondary} /> Change password
                </div>
                <div
                  data-testid="logout-button"
                  onClick={() => onLogout()}
                  onMouseEnter={(e) => { e.currentTarget.style.background = `${palette.danger}14`; }}
                  onMouseLeave={(e) => { e.currentTarget.style.background = "transparent"; }}
                  style={{ display: "flex", alignItems: "center", gap: 8, padding: "9px 12px", fontSize: 12, color: palette.danger, cursor: "pointer" }}
                >
                  <LogOut size={13} /> Log out
                </div>
              </>
            ) : (
              <div style={{ padding: 10, display: "flex", flexDirection: "column", gap: 6 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: palette.textPrimary, fontWeight: 600, marginBottom: 2 }}>
                  <KeyRound size={13} color={palette.amber} /> Change password
                </div>
                <input
                  type="password"
                  value={pwForm.current_password}
                  onChange={(e) => setPwForm({ ...pwForm, current_password: e.target.value })}
                  placeholder="Current password"
                  style={{ background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "6px 8px", color: palette.textPrimary, fontSize: 12 }}
                />
                <input
                  type="password"
                  value={pwForm.new_password}
                  onChange={(e) => setPwForm({ ...pwForm, new_password: e.target.value })}
                  placeholder="New password (min 8 chars)"
                  style={{ background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "6px 8px", color: palette.textPrimary, fontSize: 12 }}
                />
                {pwMessage && (
                  <div style={{ fontSize: 10.5, color: pwMessage.type === "error" ? palette.danger : palette.teal }}>{pwMessage.text}</div>
                )}
                <div style={{ display: "flex", gap: 6 }}>
                  <PillButton
                    tone="amber"
                    disabled={pwSaving || !pwForm.current_password || pwForm.new_password.length < 8}
                    onClick={submitPasswordChange}
                  >
                    {pwSaving ? "Saving..." : "Save"}
                  </PillButton>
                  <PillButton onClick={() => { setShowChangePassword(false); setPwForm({ current_password: "", new_password: "" }); setPwMessage(null); }}>Cancel</PillButton>
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function RailButton({ icon, label, active, onClick, testid }) {
  return (
    <div data-testid={testid || `nav-${label.toLowerCase()}`} onClick={onClick} style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 4, padding: "10px 6px", cursor: "pointer", color: active ? palette.amber : palette.textSecondary, borderLeft: active ? `2px solid ${palette.amber}` : "2px solid transparent", background: active ? palette.surfaceAlt : "transparent" }}>
      {icon}
      <span style={{ fontSize: 9, letterSpacing: 0.3 }}>{label}</span>
    </div>
  );
}

function NavRail({ view, setView, isAdmin }) {
  return (
    <div style={{ width: 56, background: palette.bg, borderRight: `1px solid ${palette.border}`, flexShrink: 0, display: "flex", flexDirection: "column", alignItems: "center", paddingTop: 14, gap: 2 }}>
      <div style={{ marginBottom: 14 }}><Database size={18} color={palette.amber} /></div>
      <RailButton icon={<MessageSquare size={17} />} label="Chat" active={view === "chat"} onClick={() => setView("chat")} />
      <RailButton icon={<LayoutDashboard size={17} />} label="Boards" testid="nav-dashboards" active={view === "dashboards"} onClick={() => setView("dashboards")} />
      <RailButton icon={<Clock size={17} />} label="Reports" testid="nav-reports" active={view === "reports"} onClick={() => setView("reports")} />
      {isAdmin && <RailButton icon={<SlidersHorizontal size={17} />} label="Admin" active={view === "admin"} onClick={() => setView("admin")} />}
    </div>
  );
}

function SectionCard({ title, icon, children, action }) {
  return (
    <div style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 10, marginBottom: 16 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "13px 16px", borderBottom: `1px solid ${palette.border}` }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, color: palette.textPrimary, fontWeight: 600 }}>{icon} {title}</div>
        {action}
      </div>
      <div style={{ padding: 16 }}>{children}</div>
    </div>
  );
}

function PillButton({ children, onClick, tone = "default", disabled, ...rest }) {
  const tones = {
    default: { border: palette.border, color: palette.textSecondary },
    amber: { border: `${palette.amber}66`, color: palette.amber },
    danger: { border: `${palette.danger}66`, color: palette.danger },
    teal: { border: `${palette.teal}66`, color: palette.teal },
  };
  const t = tones[tone];
  return (
    <button onClick={onClick} disabled={disabled} {...rest} style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 11.5, color: t.color, background: "transparent", border: `1px solid ${t.border}`, borderRadius: 6, padding: "5px 10px", cursor: disabled ? "not-allowed" : "pointer", opacity: disabled ? 0.5 : 1 }}>
      {children}
    </button>
  );
}

function TextInput({ value, onChange, placeholder, testId }) {
  return (
    <input
      data-testid={testId}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder}
      style={{ width: "100%", boxSizing: "border-box", background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}
    />
  );
}

function AddConnectionForm({ onSaved, onCancel, editingConnection }) {
  const isEdit = !!editingConnection;
  // Non-secret cloud-warehouse fields (Snowflake/BigQuery) live in
  // editingConnection.extra_params on edit — prefill those, but NEVER the
  // password or the service-account JSON (both are secrets; blank = keep current).
  const ep = (isEdit && editingConnection.extra_params) || {};
  const [form, setForm] = useState(
    isEdit
      ? {
          name: editingConnection.name || "",
          db_type: editingConnection.db_type || "postgresql",
          host: editingConnection.host || "",
          port: editingConnection.port || 5432,
          database: editingConnection.database || "",
          username: editingConnection.username || "",
          password: "",  // never prefilled — blank means "keep current password"
          account: ep.account || "",
          warehouse: ep.warehouse || "",
          role: ep.role || "",
          db_schema: ep.schema || "",
          project: ep.project || "",
          dataset: ep.dataset || "",
          service_account_json: "",  // never prefilled — blank means "keep current"
          send_result_rows_to_llm: editingConnection.send_result_rows_to_llm,
        }
      : { name: "", db_type: "postgresql", host: "", port: 5432, database: "", username: "", password: "",
          account: "", warehouse: "", role: "", db_schema: "", project: "", dataset: "", service_account_json: "",
          send_result_rows_to_llm: true }
  );
  // Comma-separated groups allowed to see/use this connection (blank = everyone).
  const [accessGroups, setAccessGroups] = useState(isEdit ? (editingConnection.access_groups || []).join(", ") : "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      if (isEdit) {
        // Only send secrets if the admin typed a new value; blank leaves them
        // unchanged (same rule for password and the BigQuery service-account JSON).
        const { password, service_account_json, ...rest } = form;
        const payload = { ...rest, port: Number(form.port) };
        if (password) payload.password = password;
        if (service_account_json) payload.service_account_json = service_account_json;
        await api.updateConnection(editingConnection.id, payload);
        const groups = accessGroups.split(",").map((g) => g.trim()).filter(Boolean);
        await api.setConnectionAccessGroups(editingConnection.id, groups);
      } else {
        await api.createConnection({ ...form, port: Number(form.port) });
      }
      onSaved();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 12, background: palette.surfaceAlt }}>
      <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 8 }}>
        <TextInput testId="conn-name-input" value={form.name} onChange={(v) => setForm({ ...form, name: v })} placeholder="Connection name (e.g. hr_db)" />
        <select data-testid="conn-db-type-select" value={form.db_type} onChange={(e) => setForm({ ...form, db_type: e.target.value })} style={{ background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
          <option value="postgresql">PostgreSQL</option>
          <option value="mysql">MySQL</option>
          <option value="sqlite">SQLite</option>
          <option value="mssql">SQL Server</option>
          <option value="snowflake">Snowflake</option>
          <option value="bigquery">BigQuery</option>
        </select>
        {/* Snowflake: account/warehouse/db/schema/role + read-only user creds. */}
        {form.db_type === "snowflake" && (
          <>
            <TextInput testId="conn-account-input" value={form.account} onChange={(v) => setForm({ ...form, account: v })} placeholder="Account (e.g. xy12345.us-east-1)" />
            <TextInput testId="conn-warehouse-input" value={form.warehouse} onChange={(v) => setForm({ ...form, warehouse: v })} placeholder="Warehouse" />
            <TextInput testId="conn-database-input" value={form.database} onChange={(v) => setForm({ ...form, database: v })} placeholder="Database name" />
            <TextInput testId="conn-schema-input" value={form.db_schema} onChange={(v) => setForm({ ...form, db_schema: v })} placeholder="Schema (optional)" />
            <TextInput testId="conn-role-input" value={form.role} onChange={(v) => setForm({ ...form, role: v })} placeholder="Role (read-only, optional)" />
            <TextInput value={form.username} onChange={(v) => setForm({ ...form, username: v })} placeholder="Username (read-only role)" />
            <TextInput value={form.password} onChange={(v) => setForm({ ...form, password: v })} placeholder={isEdit ? "Password (leave blank to keep current)" : "Password"} />
          </>
        )}
        {/* BigQuery: project/dataset + a service-account key JSON (secret). */}
        {form.db_type === "bigquery" && (
          <>
            <TextInput testId="conn-project-input" value={form.project} onChange={(v) => setForm({ ...form, project: v })} placeholder="GCP project id" />
            <TextInput testId="conn-dataset-input" value={form.dataset} onChange={(v) => setForm({ ...form, dataset: v })} placeholder="Dataset (optional)" />
          </>
        )}
        {/* The four original SQL db_types: host/port/user/password. */}
        {form.db_type !== "sqlite" && form.db_type !== "snowflake" && form.db_type !== "bigquery" && (
          <>
            <TextInput value={form.host} onChange={(v) => setForm({ ...form, host: v })} placeholder="Host" />
            <TextInput value={form.port} onChange={(v) => setForm({ ...form, port: v })} placeholder="Port" />
            <TextInput value={form.username} onChange={(v) => setForm({ ...form, username: v })} placeholder="Username (read-only role)" />
            <TextInput value={form.password} onChange={(v) => setForm({ ...form, password: v })} placeholder={isEdit ? "Password (leave blank to keep current)" : "Password"} />
          </>
        )}
        {form.db_type !== "snowflake" && form.db_type !== "bigquery" && (
          <TextInput testId="conn-database-input" value={form.database} onChange={(v) => setForm({ ...form, database: v })} placeholder={form.db_type === "sqlite" ? "Path to .db file" : "Database name"} />
        )}
      </div>
      {form.db_type === "bigquery" && (
        <div style={{ marginBottom: 8 }}>
          <textarea
            data-testid="conn-service-account-input"
            value={form.service_account_json}
            onChange={(e) => setForm({ ...form, service_account_json: e.target.value })}
            placeholder={isEdit ? "Service-account key JSON (leave blank to keep current)" : "Service-account key JSON"}
            rows={5}
            style={{ width: "100%", boxSizing: "border-box", background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12, fontFamily: "monospace" }}
          />
          <div style={{ fontSize: 10.5, color: palette.textSecondary, marginTop: 3 }}>
            Encrypted at rest. Use a service account limited to BigQuery Data Viewer + Job User (read-only). See PRIVACY.md.
          </div>
        </div>
      )}
      {isEdit && (
        <div style={{ marginBottom: 8 }}>
          <TextInput testId="conn-access-groups-input" value={accessGroups} onChange={setAccessGroups} placeholder="Allowed groups, comma-separated (e.g. hr, finance) — blank = every user" />
          <div style={{ fontSize: 10.5, color: palette.textSecondary, marginTop: 3 }}>
            Only these roles can see and query this connection. Leave empty to allow everyone. Admins always see it.
          </div>
        </div>
      )}
      <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11.5, color: palette.textSecondary, marginBottom: 8, cursor: "pointer" }}>
        <input
          data-testid="conn-send-rows-checkbox"
          type="checkbox"
          checked={form.send_result_rows_to_llm}
          onChange={(e) => setForm({ ...form, send_result_rows_to_llm: e.target.checked })}
        />
        Send result rows to the LLM for plain-language summaries (see PRIVACY.md — off = summary is computed locally instead)
      </label>
      {error && <div data-testid="conn-form-error" style={{ color: palette.danger, fontSize: 11.5, marginBottom: 8 }}>{error}</div>}
      <div style={{ display: "flex", gap: 6 }}>
        <PillButton tone="amber" onClick={save}><span data-testid="conn-save-button">{saving ? "Saving..." : isEdit ? "Save changes" : "Save connection"}</span></PillButton>
        <PillButton onClick={onCancel}>Cancel</PillButton>
      </div>
    </div>
  );
}

function AddUserForm({ onSaved, onCancel, canGrantOrgAdmin, organizations, isSuperAdmin }) {
  const [form, setForm] = useState({ name: "", email: "", password: "", group: "user", role: "member", organization_id: "" });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const [created, setCreated] = useState(null);

  useEffect(() => {
    if (isSuperAdmin && organizations.length && !form.organization_id) {
      setForm((f) => ({ ...f, organization_id: String(organizations[0].id) }));
    }
  }, [isSuperAdmin, organizations]);

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const payload = { ...form };
      if (isSuperAdmin) payload.organization_id = form.organization_id ? Number(form.organization_id) : null;
      else delete payload.organization_id;
      const res = await api.createUser(payload);
      setCreated(res);
      onSaved();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  if (created) {
    return (
      <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 12, background: palette.surfaceAlt }}>
        <div style={{ fontSize: 12, color: palette.teal, marginBottom: 6 }}>User created: {created.email}</div>
        <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 8 }}>
          Share this password with them — it won't be shown here again. They can log in and use their account.
        </div>
        <PillButton onClick={onCancel}>Close</PillButton>
      </div>
    );
  }

  return (
    <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 12, background: palette.surfaceAlt }}>
      <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 8 }}>
        <TextInput value={form.name} onChange={(v) => setForm({ ...form, name: v })} placeholder="Name" />
        <TextInput value={form.email} onChange={(v) => setForm({ ...form, email: v })} placeholder="Email" />
        <TextInput value={form.password} onChange={(v) => setForm({ ...form, password: v })} placeholder="Temporary password (min 8 chars)" />
        <TextInput value={form.group} onChange={(v) => setForm({ ...form, group: v })} placeholder="Access role label (e.g. hr, finance)" />
        <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })} style={{ background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
          <option value="member">Member</option>
          {canGrantOrgAdmin && <option value="org_admin">Org Admin</option>}
        </select>
        {isSuperAdmin && (
          <select value={form.organization_id} onChange={(e) => setForm({ ...form, organization_id: e.target.value })} style={{ background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
            {organizations.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
          </select>
        )}
      </div>
      {isSuperAdmin && !organizations.length && (
        <div style={{ fontSize: 11, color: palette.amber, marginBottom: 8 }}>First create an organization in the "Organizations" section — you can't add a user before that.</div>
      )}
      {error && <div style={{ color: palette.danger, fontSize: 11.5, marginBottom: 8 }}>{error}</div>}
      <div style={{ display: "flex", gap: 6 }}>
        <PillButton tone="amber" onClick={save} disabled={isSuperAdmin && !organizations.length}>{saving ? "Saving..." : "Create user"}</PillButton>
        <PillButton onClick={onCancel}>Cancel</PillButton>
      </div>
    </div>
  );
}

function AddOrganizationForm({ onSaved, onCancel }) {
  const [form, setForm] = useState({ name: "", slug: "", whatsapp_number: "" });
  const [adminForm, setAdminForm] = useState({ name: "", email: "", password: "" });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const [createdOrg, setCreatedOrg] = useState(null);
  const [createdAdmin, setCreatedAdmin] = useState(null);

  const saveOrg = async () => {
    setSaving(true);
    setError(null);
    try {
      const org = await api.createOrganization({ ...form, whatsapp_number: form.whatsapp_number || null });
      setCreatedOrg(org);
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  const saveAdmin = async () => {
    setSaving(true);
    setError(null);
    try {
      const admin = await api.createOrgAdmin(createdOrg.id, adminForm);
      setCreatedAdmin(admin);
      onSaved();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  if (createdOrg && !createdAdmin) {
    return (
      <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 12, background: palette.surfaceAlt }}>
        <div style={{ fontSize: 12, color: palette.teal, marginBottom: 8 }}>Organization "{createdOrg.name}" created — now create its first org_admin.</div>
        <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 8 }}>
          <TextInput value={adminForm.name} onChange={(v) => setAdminForm({ ...adminForm, name: v })} placeholder="Admin name" />
          <TextInput value={adminForm.email} onChange={(v) => setAdminForm({ ...adminForm, email: v })} placeholder="Admin email" />
          <TextInput value={adminForm.password} onChange={(v) => setAdminForm({ ...adminForm, password: v })} placeholder="Temporary password" />
        </div>
        {error && <div style={{ color: palette.danger, fontSize: 11.5, marginBottom: 8 }}>{error}</div>}
        <div style={{ display: "flex", gap: 6 }}>
          <PillButton tone="amber" onClick={saveAdmin}>{saving ? "Saving..." : "Create org admin"}</PillButton>
          <PillButton onClick={onCancel}>Skip / Close</PillButton>
        </div>
      </div>
    );
  }

  if (createdAdmin) {
    return (
      <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 12, background: palette.surfaceAlt }}>
        <div style={{ fontSize: 12, color: palette.teal, marginBottom: 6 }}>Done — {createdAdmin.email} is org_admin for the new organization.</div>
        <PillButton onClick={onCancel}>Close</PillButton>
      </div>
    );
  }

  return (
    <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 12, background: palette.surfaceAlt }}>
      <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 8 }}>
        <TextInput value={form.name} onChange={(v) => setForm({ ...form, name: v })} placeholder="Company name" />
        <TextInput value={form.slug} onChange={(v) => setForm({ ...form, slug: v })} placeholder="Slug (unique, e.g. acme)" />
        <TextInput value={form.whatsapp_number} onChange={(v) => setForm({ ...form, whatsapp_number: v })} placeholder="WhatsApp number, e.g. +14155238886 (optional)" />
      </div>
      {error && <div style={{ color: palette.danger, fontSize: 11.5, marginBottom: 8 }}>{error}</div>}
      <div style={{ display: "flex", gap: 6 }}>
        <PillButton tone="amber" onClick={saveOrg}>{saving ? "Saving..." : "Create organization"}</PillButton>
        <PillButton onClick={onCancel}>Cancel</PillButton>
      </div>
    </div>
  );
}

function AddRuleForm({ connectionId, knownGroups, schema, editingRule, onSaved, onCancel }) {
  const tableNames = schema ? Object.keys(schema) : [];
  const [form, setForm] = useState(
    editingRule
      ? {
          table_name: editingRule.table,
          column_name: editingRule.column === "*" ? "" : editingRule.column,
          rule_type: editingRule.rule_type,
          owner_column: editingRule.owner_column || "",
          applies_to_group: editingRule.group,
        }
      : { table_name: tableNames[0] || "", column_name: "", rule_type: "block", owner_column: "", applies_to_group: "" }
  );
  const [blockScope, setBlockScope] = useState(editingRule && editingRule.column === "*" ? "table" : "column");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const save = async () => {
    setError(null);
    if (!form.table_name) {
      setError("Select a table.");
      return;
    }
    if (!form.applies_to_group.trim()) {
      setError("Enter a role (like 'Accountant', 'hr') — a role name, not a user's name.");
      return;
    }
    if (form.rule_type === "block" && blockScope === "column" && !form.column_name.trim()) {
      setError("Enter a column name, or choose 'Block the whole table'.");
      return;
    }
    setSaving(true);
    try {
      const payload = {
        ...form,
        column_name: form.rule_type === "block" && blockScope === "table" ? "*" : form.column_name,
      };
      if (editingRule) {
        await api.updateRule(editingRule.id, { ...payload, connection_id: connectionId });
      } else {
        await api.addRule({ ...payload, connection_id: connectionId });
      }
      onSaved();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 12, background: palette.surfaceAlt }}>
      <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 8 }}>
        <select value={form.table_name} onChange={(e) => setForm({ ...form, table_name: e.target.value })} style={{ background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
          {tableNames.length === 0 && <option value="">No schema loaded</option>}
          {tableNames.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
        <select value={form.rule_type} onChange={(e) => setForm({ ...form, rule_type: e.target.value })} style={{ background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
          <option value="block">Block</option>
          <option value="own_row">Own row only</option>
        </select>
      </div>

      {form.rule_type === "block" && (
        <div style={{ marginBottom: 8 }}>
          <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 6 }}>Kya block karna hai?</div>
          <div style={{ display: "flex", gap: 14, marginBottom: blockScope === "column" ? 8 : 0 }}>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, color: palette.textPrimary, cursor: "pointer" }}>
              <input type="radio" checked={blockScope === "table"} onChange={() => setBlockScope("table")} />
              Block the whole table
            </label>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, color: palette.textPrimary, cursor: "pointer" }}>
              <input type="radio" checked={blockScope === "column"} onChange={() => setBlockScope("column")} />
              Block only column(s)
            </label>
          </div>
          {blockScope === "table" && (
            <div style={{ fontSize: 11, color: palette.textSecondary }}>
              For this role, the "{form.table_name || "this"}" table is fully hidden — no data, and no answers about it.
            </div>
          )}
          {blockScope === "column" && (
            <select value={form.column_name} onChange={(e) => setForm({ ...form, column_name: e.target.value })} style={{ width: "100%", background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
              <option value="">Select a column</option>
              {schema?.[form.table_name]?.columns.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
            </select>
          )}
        </div>
      )}

      <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 8 }}>
        <div>
          <div style={{ fontSize: 10.5, color: palette.textSecondary, marginBottom: 4 }}>Role (not a name — like "Accountant", "hr")</div>
          <input
            list="known-groups"
            value={form.applies_to_group}
            onChange={(e) => setForm({ ...form, applies_to_group: e.target.value })}
            placeholder="e.g. Accountant, hr"
            style={{ width: "100%", boxSizing: "border-box", background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}
          />
          <datalist id="known-groups">
            {knownGroups.map((g) => <option key={g} value={g} />)}
          </datalist>
        </div>
        {form.rule_type === "own_row" && (
          <TextInput value={form.owner_column} onChange={(v) => setForm({ ...form, owner_column: v })} placeholder="Owner column (e.g. user_id)" />
        )}
      </div>

      {error && <div style={{ color: palette.danger, fontSize: 11.5, marginBottom: 8 }}>{error}</div>}
      <div style={{ display: "flex", gap: 6 }}>
        <PillButton tone="amber" onClick={save}>{saving ? "Saving..." : editingRule ? "Update rule" : "Save rule"}</PillButton>
        <PillButton onClick={onCancel}>Cancel</PillButton>
      </div>
    </div>
  );
}

function AddIdentityMapForm({ connectionId, users, schema, editingMap, onSaved, onCancel }) {
  const tableNames = schema ? Object.keys(schema) : [];
  const [form, setForm] = useState(
    editingMap
      ? { user_id: editingMap.user_id, table_name: editingMap.table_name, match_column: editingMap.match_column, match_value: editingMap.match_value }
      : { user_id: users[0]?.id || "", table_name: tableNames[0] || "", match_column: "", match_value: "" }
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const columnsForTable = schema?.[form.table_name]?.columns || [];

  const save = async () => {
    if (!form.table_name || !form.match_column) {
      setError("Select both a table and a column.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      if (editingMap) {
        await api.updateIdentityMap(editingMap.id, { ...form, user_id: Number(form.user_id), connection_id: connectionId });
      } else {
        await api.addIdentityMap({ ...form, user_id: Number(form.user_id), connection_id: connectionId });
      }
      onSaved();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 12, background: palette.surfaceAlt }}>
      <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 8 }}>
        <select value={form.user_id} onChange={(e) => setForm({ ...form, user_id: e.target.value })} style={{ background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
          {users.map((u) => <option key={u.id} value={u.id}>{u.name} ({u.email})</option>)}
        </select>
        <select value={form.table_name} onChange={(e) => setForm({ ...form, table_name: e.target.value, match_column: "" })} style={{ background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
          {tableNames.length === 0 && <option value="">No schema loaded</option>}
          {tableNames.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
        <select value={form.match_column} onChange={(e) => setForm({ ...form, match_column: e.target.value })} style={{ background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
          <option value="">Select a match column</option>
          {columnsForTable.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
        </select>
        <TextInput value={form.match_value} onChange={(v) => setForm({ ...form, match_value: v })} placeholder="Match value (e.g. fatima@company.sa)" />
      </div>
      {error && <div style={{ color: palette.danger, fontSize: 11.5, marginBottom: 8 }}>{error}</div>}
      <div style={{ display: "flex", gap: 6 }}>
        <PillButton tone="amber" onClick={save}>{saving ? "Saving..." : editingMap ? "Update mapping" : "Save mapping"}</PillButton>
        <PillButton onClick={onCancel}>Cancel</PillButton>
      </div>
    </div>
  );
}

function LoginScreen({ onAuthed, notice }) {
  // Public self-serve signup is disabled backend-side once any account
  // exists (see main.py's /auth/signup — org creation, and every org's
  // first org_admin, is super_admin-only after that). signupAvailable
  // mirrors that same is_first_user gate (via /auth/config) so a genuinely
  // fresh deployment can still bootstrap its first (super_admin) account
  // through the product UI, but the link never appears again once any
  // account exists — real users after that are created by an org_admin
  // (Admin panel -> Users & Roles -> Add user) or a super_admin
  // provisioning a new organization, never through self-serve signup.
  const [mode, setMode] = useState("login"); // "login" | "signup"
  const [form, setForm] = useState({ name: "", email: "", password: "" });
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);
  const [validationError, setValidationError] = useState(null);
  const [ssoEnabled, setSsoEnabled] = useState(false);
  const [samlEnabled, setSamlEnabled] = useState(false);
  const [signupAvailable, setSignupAvailable] = useState(false);

  useEffect(() => {
    api.getAuthConfig().then((c) => {
      setSsoEnabled(c.sso_enabled);
      setSamlEnabled(c.saml_enabled);
      setSignupAvailable(!!c.signup_available);
    }).catch(() => {});
  }, []);

  const submit = async (e) => {
    e.preventDefault();
    const email = form.email.trim();
    const password = form.password;
    const nextError = !email ? "Please enter your email." : !password ? "Please enter your password." : null;
    setValidationError(nextError);
    setError(nextError);
    if (nextError) return;

    setError(null);
    setLoading(true);
    try {
      const res = mode === "signup" && signupAvailable
        ? await api.signup({ name: form.name, email, password, group: "admin" })
        : await api.login({ email, password });
      setToken(res.token);
      setStoredUser(res.user);
      onAuthed(res.user);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
      setValidationError(null);
    }
  };

  return (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "center", height: "100vh", background: palette.bg, fontFamily: "Inter, system-ui, sans-serif" }}>
      <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet" />
      <form onSubmit={submit} style={{ width: 320, background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 12, padding: 24 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, fontFamily: "'JetBrains Mono', monospace", fontSize: 17, color: palette.textPrimary, fontWeight: 600, marginBottom: 4 }}>
          <Database size={18} color={palette.amber} />
          queryfloor
        </div>
        <div style={{ fontSize: 12, color: palette.textSecondary, marginBottom: 20 }}>
          {mode === "signup" ? "Create a new account" : "Log in to your account"}
        </div>

        {notice && <div data-testid="session-notice" style={{ color: palette.amber, fontSize: 11.5, marginBottom: 10 }}>{notice}</div>}

        {mode === "signup" && signupAvailable && (
          <div style={{ marginBottom: 10 }}>
            <TextInput testId="signup-name-input" value={form.name} onChange={(v) => setForm({ ...form, name: v })} placeholder="Full name" />
          </div>
        )}
        <div style={{ marginBottom: 10 }}>
          <TextInput testId="email-input" value={form.email} onChange={(v) => setForm({ ...form, email: v })} placeholder="Email" />
        </div>
        <div style={{ marginBottom: 14 }}>
          <input
            data-testid="password-input"
            type="password"
            value={form.password}
            onChange={(e) => setForm({ ...form, password: e.target.value })}
            placeholder="Password"
            style={{ width: "100%", boxSizing: "border-box", background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}
          />
        </div>

        {error && <div data-testid="login-error" style={{ color: palette.danger, fontSize: 11.5, marginBottom: 10 }}>{error}</div>}

        <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
        <button
          data-testid="auth-submit"
          type="submit"
          disabled={loading}
          style={{ width: "100%", background: palette.amber, color: "#0F1419", border: "none", borderRadius: 6, padding: "9px 0", fontSize: 13, fontWeight: 600, cursor: loading ? "wait" : "pointer", marginBottom: 10, opacity: loading ? 0.85 : 1 }}
        >
          {loading ? (
            <span style={{ display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 8 }}>
              <Loader2 size={14} className="spin" style={{ animation: "spin 1s linear infinite" }} />
              Signing in...
            </span>
          ) : mode === "signup" && signupAvailable ? "Sign up" : "Log in"}
        </button>

        {(ssoEnabled || samlEnabled) && (
          <>
            <div style={{ display: "flex", alignItems: "center", gap: 8, margin: "4px 0 10px", fontSize: 10.5, color: palette.textSecondary }}>
              <div style={{ flex: 1, height: 1, background: palette.border }} />
              OR
              <div style={{ flex: 1, height: 1, background: palette.border }} />
            </div>
            {ssoEnabled && (
              <button
                type="button"
                data-testid="sso-login-button"
                onClick={() => { window.location.href = `${API_BASE}/auth/sso/login`; }}
                style={{ width: "100%", background: palette.surfaceAlt, color: palette.textPrimary, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "9px 0", fontSize: 13, fontWeight: 600, cursor: "pointer", marginBottom: 10 }}
              >
                Continue with SSO
              </button>
            )}
            {samlEnabled && (
              <button
                type="button"
                data-testid="saml-login-button"
                onClick={() => { window.location.href = `${API_BASE}/auth/saml/login`; }}
                style={{ width: "100%", background: palette.surfaceAlt, color: palette.textPrimary, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "9px 0", fontSize: 13, fontWeight: 600, cursor: "pointer", marginBottom: 10 }}
              >
                Continue with SAML SSO
              </button>
            )}
          </>
        )}

        {signupAvailable && (
          <div style={{ fontSize: 11.5, color: palette.textSecondary, textAlign: "center" }}>
            {mode === "login" ? (
              <>New here? <span data-testid="switch-to-signup" onClick={() => setMode("signup")} style={{ color: palette.amber, cursor: "pointer" }}>Sign up</span></>
            ) : (
              <>Already have an account? <span data-testid="switch-to-login" onClick={() => setMode("login")} style={{ color: palette.amber, cursor: "pointer" }}>Log in</span></>
            )}
          </div>
        )}
      </form>
    </div>
  );
}

function UserRoleRow({ user, onUpdated, canGrantOrgAdmin, orgName, showOrgColumn, currentUserId, currentUserRole }) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(user.group);
  const [savingRole, setSavingRole] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savingStatus, setSavingStatus] = useState(false);

  const isSelf = user.id === currentUserId;
  // Mirrors the backend's own rule (main.py update_user_status): only a
  // super_admin may disable another super_admin's account.
  const canToggleStatus = !isSelf && (user.role !== "super_admin" || currentUserRole === "super_admin");

  const toggleStatus = async () => {
    setSavingStatus(true);
    try {
      await api.updateUserStatus(user.id, !user.is_active);
      onUpdated();
    } finally {
      setSavingStatus(false);
    }
  };

  const save = async () => {
    setSaving(true);
    try {
      await api.updateUserGroup(user.id, value.trim());
      setEditing(false);
      onUpdated();
    } finally {
      setSaving(false);
    }
  };

  const changeRole = async (e) => {
    const newRole = e.target.value;
    setSavingRole(true);
    try {
      await api.updateUserRole(user.id, newRole);
      onUpdated();
    } finally {
      setSavingRole(false);
    }
  };

  return (
    <tr style={{ borderBottom: `1px solid ${palette.border}` }}>
      <td style={{ padding: "9px 10px" }}>
        <div style={{ fontSize: 12.5, color: palette.textPrimary }}>{user.name}</div>
        <div style={{ fontSize: 10.5, color: palette.textSecondary }}>{user.email}</div>
      </td>
      {showOrgColumn && (
        <td style={{ padding: "9px 10px" }}>
          <span style={{ fontSize: 10.5, padding: "3px 8px", borderRadius: 5, background: palette.surfaceAlt, color: palette.textSecondary }}>
            {orgName || "no org"}
          </span>
        </td>
      )}
      <td style={{ padding: "9px 10px" }}>
        {editing ? (
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <input
              value={value}
              onChange={(e) => setValue(e.target.value)}
              style={{ width: 90, background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "5px 8px", color: palette.textPrimary, fontSize: 12 }}
            />
            <PillButton tone="amber" onClick={save}>{saving ? "..." : "Save"}</PillButton>
            <PillButton onClick={() => { setEditing(false); setValue(user.group); }}>Cancel</PillButton>
          </div>
        ) : (
          <span style={{ fontSize: 10.5, padding: "3px 8px", borderRadius: 5, background: isOrgAdminUser(user) ? `${palette.amber}22` : palette.surfaceAlt, color: isOrgAdminUser(user) ? palette.amber : palette.textSecondary }}>
            {user.group}
          </span>
        )}
      </td>
      <td style={{ padding: "9px 10px" }}>
        {user.role !== "super_admin" ? (
          <select
            value={user.role || "member"}
            onChange={changeRole}
            disabled={savingRole}
            style={{ fontSize: 10.5, background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 5, padding: "3px 6px", color: palette.textPrimary }}
          >
            <option value="member">member</option>
            {(canGrantOrgAdmin || user.role === "org_admin") && <option value="org_admin">org_admin</option>}
          </select>
        ) : (
          <span style={{ fontSize: 10.5, color: palette.amber }}>super_admin</span>
        )}
      </td>
      <td style={{ padding: "9px 10px" }}>
        <PillButton
          tone={user.is_active ? "default" : "amber"}
          onClick={canToggleStatus ? toggleStatus : undefined}
          disabled={!canToggleStatus || savingStatus}
          title={isSelf ? "You can't disable your own account" : undefined}
        >
          {savingStatus ? "…" : user.is_active ? "Active" : "Disabled"}
        </PillButton>
      </td>
      <td style={{ padding: "9px 10px", textAlign: "right" }}>
        {!editing && <PillButton onClick={() => setEditing(true)}><Pencil size={11} /></PillButton>}
      </td>
    </tr>
  );
}

function RoleCapabilitiesCard({ activeConnectionId, knownGroups, schema }) {
  const [caps, setCaps] = useState([]);
  const [selectedGroup, setSelectedGroup] = useState("");
  const [selectedTable, setSelectedTable] = useState("");
  const [reports, setReports] = useState(true);
  const [bulkList, setBulkList] = useState(true);
  const [exportAllowed, setExportAllowed] = useState(true);
  const [maxRows, setMaxRows] = useState("");
  const [saving, setSaving] = useState(false);

  const tableNames = schema ? Object.keys(schema) : [];

  const load = async () => {
    if (!activeConnectionId) return setCaps([]);
    setCaps(await api.listCapabilities(activeConnectionId));
  };

  useEffect(() => { load(); }, [activeConnectionId]);

  useEffect(() => {
    if (!knownGroups.length) return;
    if (!selectedGroup) setSelectedGroup(knownGroups[0]);
  }, [knownGroups]);

  useEffect(() => {
    if (!tableNames.length) return;
    if (!selectedTable) setSelectedTable(tableNames[0]);
  }, [schema]);

  const save = async () => {
    if (!selectedGroup || !selectedTable || !activeConnectionId) return;
    setSaving(true);
    try {
      await api.setCapability({
        connection_id: activeConnectionId,
        group: selectedGroup,
        table_name: selectedTable,
        can_view_reports: reports,
        can_bulk_list: bulkList,
        can_export: exportAllowed,
        max_rows: maxRows === "" ? null : Number(maxRows),
      });
      load();
    } finally {
      setSaving(false);
    }
  };

  return (
    <SectionCard title="Role Capabilities" icon={<SlidersHorizontal size={14} color={palette.amber} />}>
      {!activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>Select a connection in the top bar first.</div>}
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 12 }}>
        Set this per role and per table — e.g. the "insurance" role can run reports on the claims table, but on employees it can only look up a specific salary (no bulk list or totals).
      </div>

      {activeConnectionId && (
        <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 14, background: palette.surfaceAlt }}>
          <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 10 }}>
            <div>
              <select
                value={knownGroups.includes(selectedGroup) ? selectedGroup : "__new__"}
                onChange={(e) => setSelectedGroup(e.target.value === "__new__" ? "" : e.target.value)}
                style={{ width: "100%", background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5, marginBottom: knownGroups.includes(selectedGroup) ? 0 : 6 }}
              >
                {knownGroups.map((g) => <option key={g} value={g}>{g}</option>)}
                <option value="__new__">+ Type a new role</option>
              </select>
              {!knownGroups.includes(selectedGroup) && (
                <input
                  value={selectedGroup}
                  onChange={(e) => setSelectedGroup(e.target.value)}
                  placeholder="Role naam (e.g. insurance)"
                  style={{ width: "100%", boxSizing: "border-box", background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}
                />
              )}
            </div>
            <select value={selectedTable} onChange={(e) => setSelectedTable(e.target.value)} style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
              {tableNames.length === 0 && <option value="">Select a connection with schema</option>}
              <option value="*">★ All tables (default for everything)</option>
              {tableNames.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 8, marginBottom: 12 }}>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, color: palette.textPrimary, cursor: "pointer" }}>
              <input type="checkbox" checked={bulkList} onChange={(e) => setBulkList(e.target.checked)} />
              Full list allowed (agar off — sirf ek specific record lookup chalega, jaise "Ahmed ki salary")
            </label>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, color: palette.textPrimary, cursor: "pointer" }}>
              <input type="checkbox" checked={reports} onChange={(e) => setReports(e.target.checked)} />
              Reports / totals allowed (SUM, AVG, COUNT, GROUP BY)
            </label>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, color: palette.textPrimary, cursor: "pointer" }}>
              <input type="checkbox" checked={exportAllowed} onChange={(e) => setExportAllowed(e.target.checked)} />
              CSV export allowed
            </label>
          </div>
          <div style={{ marginBottom: 12 }}>
            <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 4 }}>Max rows per query (khali chhodo default ke liye)</div>
            <input
              type="number"
              value={maxRows}
              onChange={(e) => setMaxRows(e.target.value)}
              placeholder="e.g. 100"
              style={{ width: 140, boxSizing: "border-box", background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}
            />
          </div>
          <PillButton tone="amber" onClick={save}>{saving ? "Saving..." : `Save for "${selectedGroup}" on "${selectedTable === "*" ? "all tables" : selectedTable}"`}</PillButton>
        </div>
      )}

      {caps.map((c) => (
        <div key={c.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "8px 0", borderBottom: `1px solid ${palette.border}` }}>
          <div style={{ fontSize: 12.5, color: palette.textPrimary, fontFamily: "'JetBrains Mono', monospace" }}>{c.group} <span style={{ color: palette.textSecondary }}>· {c.table_name === "*" ? "★ all tables" : c.table_name}</span></div>
          <div style={{ fontSize: 11, color: palette.textSecondary, display: "flex", gap: 10 }}>
            <span>{c.can_bulk_list ? "✅ full list" : "🔒 lookup only"}</span>
            <span>{c.can_view_reports ? "✅ reports" : "❌ reports"}</span>
            <span>{c.can_export ? "✅ export" : "❌ export"}</span>
            <span>max: {c.max_rows ?? "default"}</span>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <PillButton onClick={() => {
              setSelectedGroup(c.group);
              setSelectedTable(c.table_name);
              setBulkList(c.can_bulk_list);
              setReports(c.can_view_reports);
              setExportAllowed(c.can_export);
              setMaxRows(c.max_rows ?? "");
            }}><Pencil size={11} /></PillButton>
            <PillButton tone="danger" onClick={async () => { await api.deleteCapability(c.id); load(); }}><Trash2 size={11} /></PillButton>
          </div>
        </div>
      ))}
    </SectionCard>
  );
}

function TriStateSelect({ value, onChange, label }) {
  // value: null (inherit) | true (allow) | false (block)
  const toStr = (v) => (v === null ? "inherit" : v ? "allow" : "block");
  const fromStr = (s) => (s === "inherit" ? null : s === "allow");
  return (
    <div>
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 4 }}>{label}</div>
      <select
        value={toStr(value)}
        onChange={(e) => onChange(fromStr(e.target.value))}
        style={{ width: "100%", background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "6px 8px", color: palette.textPrimary, fontSize: 12 }}
      >
        <option value="inherit">Inherit (role default)</option>
        <option value="allow">Allow</option>
        <option value="block">Block</option>
      </select>
    </div>
  );
}

function UserOverridesCard({ activeConnectionId, users, schema }) {
  const [overrides, setOverrides] = useState([]);
  const [selectedUser, setSelectedUser] = useState("");
  const [selectedTable, setSelectedTable] = useState("");
  const [reports, setReports] = useState(null);
  const [bulkList, setBulkList] = useState(null);
  const [exportAllowed, setExportAllowed] = useState(null);
  const [saving, setSaving] = useState(false);

  const tableNames = schema ? Object.keys(schema) : [];

  const load = async () => {
    if (!activeConnectionId) return setOverrides([]);
    setOverrides(await api.listCapabilityOverrides(activeConnectionId));
  };

  useEffect(() => { load(); }, [activeConnectionId]);
  useEffect(() => { if (users.length && !selectedUser) setSelectedUser(users[0].id); }, [users]);
  useEffect(() => { if (tableNames.length && !selectedTable) setSelectedTable(tableNames[0]); }, [schema]);

  const save = async () => {
    if (!selectedUser || !selectedTable || !activeConnectionId) return;
    setSaving(true);
    try {
      await api.setCapabilityOverride({
        user_id: Number(selectedUser),
        connection_id: activeConnectionId,
        table_name: selectedTable,
        can_view_reports: reports,
        can_bulk_list: bulkList,
        can_export: exportAllowed,
      });
      setReports(null); setBulkList(null); setExportAllowed(null);
      load();
    } finally {
      setSaving(false);
    }
  };

  const labelFor = (v) => (v === null ? "inherit" : v ? "allow" : "block");

  return (
    <SectionCard title="User Overrides" icon={<Pencil size={14} color={palette.amber} />}>
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 12 }}>
        Give one user an exception from their role's defaults — everything else follows the role's rules; only what you set here is overridden.
      </div>

      {activeConnectionId && (
        <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 14, background: palette.surfaceAlt }}>
          <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 10 }}>
            <select value={selectedUser} onChange={(e) => setSelectedUser(e.target.value)} style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
              {users.map((u) => <option key={u.id} value={u.id}>{u.name} ({u.group})</option>)}
            </select>
            <select value={selectedTable} onChange={(e) => setSelectedTable(e.target.value)} style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
              {tableNames.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 10, marginBottom: 12 }}>
            <TriStateSelect label="Full list" value={bulkList} onChange={setBulkList} />
            <TriStateSelect label="Reports" value={reports} onChange={setReports} />
            <TriStateSelect label="Export" value={exportAllowed} onChange={setExportAllowed} />
          </div>
          <PillButton tone="amber" onClick={save}>{saving ? "Saving..." : "Save override"}</PillButton>
        </div>
      )}

      {overrides.map((o) => (
        <div key={o.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "8px 0", borderBottom: `1px solid ${palette.border}` }}>
          <div style={{ fontSize: 12.5, color: palette.textPrimary }}>{o.user_name} <span style={{ color: palette.textSecondary, fontFamily: "'JetBrains Mono', monospace" }}>· {o.table_name}</span></div>
          <div style={{ fontSize: 11, color: palette.textSecondary, display: "flex", gap: 10 }}>
            <span>list: {labelFor(o.can_bulk_list)}</span>
            <span>reports: {labelFor(o.can_view_reports)}</span>
            <span>export: {labelFor(o.can_export)}</span>
          </div>
          <PillButton tone="danger" onClick={async () => { await api.deleteCapabilityOverride(o.id); load(); }}><Trash2 size={11} /></PillButton>
        </div>
      ))}
    </SectionCard>
  );
}

function SqlPromptCard() {
  const [prompt, setPrompt] = useState("");
  const [isDefault, setIsDefault] = useState(true);
  const [updatedAt, setUpdatedAt] = useState(null);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [loaded, setLoaded] = useState(false);

  const load = async () => {
    const res = await api.getSqlPrompt();
    setPrompt(res.prompt);
    setIsDefault(res.is_default);
    setUpdatedAt(res.updated_at);
    setDirty(false);
    setLoaded(true);
  };

  useEffect(() => { load(); }, []);

  const save = async () => {
    setSaving(true);
    try {
      await api.updateSqlPrompt(prompt);
      await load();
    } finally {
      setSaving(false);
    }
  };

  const reset = async () => {
    if (!confirm("Reset to the default prompt? Your changes will be lost.")) return;
    setSaving(true);
    try {
      await api.resetSqlPrompt();
      await load();
    } finally {
      setSaving(false);
    }
  };

  return (
    <SectionCard
      title="SQL Generation Prompt"
      icon={<FileClock size={14} color={palette.amber} />}
      action={
        <div style={{ display: "flex", gap: 6 }}>
          {!isDefault && <PillButton onClick={reset} disabled={saving}>Reset to default</PillButton>}
          <PillButton tone="amber" onClick={save} disabled={saving || !dirty}>{saving ? "Saving..." : "Save prompt"}</PillButton>
        </div>
      }
    >
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 10 }}>
        This is the system prompt sent to the AI with the schema on every query — edit it here,
        no code change or restart needed. {isDefault ? "The default prompt is in use." : `A custom prompt is active${updatedAt ? ` · last saved ${new Date(updatedAt).toLocaleString()}` : ""}.`}
      </div>
      {loaded && (
        <textarea
          value={prompt}
          onChange={(e) => { setPrompt(e.target.value); setDirty(true); }}
          rows={14}
          style={{
            width: "100%", boxSizing: "border-box", background: palette.surface,
            border: `1px solid ${palette.border}`, borderRadius: 6, padding: 10,
            color: palette.textPrimary, fontSize: 12, fontFamily: "'JetBrains Mono', monospace",
            resize: "vertical", lineHeight: 1.5,
          }}
        />
      )}
      <div style={{ marginTop: 8, fontSize: 10.5, color: palette.textSecondary, display: "flex", alignItems: "center", gap: 5 }}>
        <AlertCircle size={10} /> A bad edit to the prompt can break SQL generation — always run a test query before saving.
      </div>
    </SectionCard>
  );
}

function LlmConfigCard() {
  // Per-organization LLM override. When a provider + API key are set, this org's
  // chat queries use its OWN LLM account (the key is stored encrypted on the
  // backend and NEVER returned here — we only ever see a "set" flag + masked hint).
  const PROVIDERS = [
    { value: "", label: "Platform default (global)" },
    { value: "groq", label: "Groq" },
    { value: "openai", label: "OpenAI" },
    { value: "claude", label: "Claude" },
    { value: "gemini", label: "Gemini" },
    { value: "openrouter", label: "OpenRouter" },
  ];
  const [provider, setProvider] = useState("");
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");            // blank = leave stored key unchanged
  const [keySet, setKeySet] = useState(false);
  const [keyMasked, setKeyMasked] = useState(null);
  const [saving, setSaving] = useState(false);
  const [note, setNote] = useState(null);
  const [loaded, setLoaded] = useState(false);

  const load = async () => {
    try {
      const res = await api.getLlmConfig();
      setProvider(res.llm_provider || "");
      setModel(res.llm_model || "");
      setKeySet(!!res.llm_api_key_set);
      setKeyMasked(res.llm_api_key_masked || null);
      setApiKey("");
      setLoaded(true);
    } catch { /* not an org_admin, or backend doesn't have it yet — ignore */ }
  };

  useEffect(() => { load(); }, []);

  const save = async () => {
    setSaving(true);
    setNote(null);
    try {
      // Only send llm_api_key when the admin actually typed something — omitting
      // it means "keep the current stored key" (backend uses model_fields_set).
      const payload = { llm_provider: provider || "", llm_model: model || "" };
      if (apiKey !== "") payload.llm_api_key = apiKey;
      await api.updateLlmConfig(payload);
      await load();
      setNote("Saved.");
    } catch (e) {
      setNote(e?.message || "Could not save — check the provider and key.");
    } finally {
      setSaving(false);
    }
  };

  const clearOverride = async () => {
    if (!confirm("Clear this organization's LLM key and fall back to the platform default?")) return;
    setSaving(true);
    setNote(null);
    try {
      // Explicit empty string clears the whole override on the backend.
      await api.updateLlmConfig({ llm_api_key: "" });
      await load();
      setNote("Reverted to the platform default.");
    } catch (e) {
      setNote(e?.message || "Could not clear the override.");
    } finally {
      setSaving(false);
    }
  };

  const inputStyle = { width: "100%", boxSizing: "border-box", background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 };

  return (
    <SectionCard
      title="LLM Provider"
      icon={<Cpu size={14} color={palette.amber} />}
      action={
        <div style={{ display: "flex", gap: 6 }}>
          {keySet && <PillButton onClick={clearOverride} disabled={saving}>Use platform default</PillButton>}
          <PillButton tone="amber" onClick={save} disabled={saving}><span data-testid="llm-config-save">{saving ? "Saving..." : "Save"}</span></PillButton>
        </div>
      }
    >
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 12 }}>
        Set your organization's own LLM provider, model and API key — your chat queries then use (and bill to) your own account.
        Leave everything blank to use the platform default.
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <div>
          <div style={{ fontSize: 10.5, color: palette.textSecondary, marginBottom: 4, textTransform: "uppercase", letterSpacing: 0.4 }}>Provider</div>
          <select
            data-testid="llm-config-provider"
            value={provider}
            onChange={(e) => setProvider(e.target.value)}
            style={inputStyle}
          >
            {PROVIDERS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
          </select>
        </div>

        <div>
          <div style={{ fontSize: 10.5, color: palette.textSecondary, marginBottom: 4, textTransform: "uppercase", letterSpacing: 0.4 }}>Model (optional)</div>
          <input
            data-testid="llm-config-model"
            value={model}
            onChange={(e) => setModel(e.target.value)}
            placeholder="Leave blank for the provider's default model"
            style={inputStyle}
          />
        </div>

        <div>
          <div style={{ fontSize: 10.5, color: palette.textSecondary, marginBottom: 4, textTransform: "uppercase", letterSpacing: 0.4 }}>
            API key {keySet && <span style={{ color: palette.teal, textTransform: "none", letterSpacing: 0 }}>· key is set{keyMasked ? ` (${keyMasked})` : ""}</span>}
          </div>
          <input
            data-testid="llm-config-api-key"
            type="password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder={keySet ? "•••••••• (leave blank to keep the current key)" : "Paste your provider API key"}
            style={inputStyle}
          />
        </div>
      </div>

      <div style={{ marginTop: 10, fontSize: 10.5, color: palette.textSecondary, display: "flex", alignItems: "center", gap: 5 }}>
        <Lock size={10} /> Leave the key blank to keep the current one; clear it (via "Use platform default") to fall back to the platform default. The key is stored encrypted and never shown again.
      </div>
      {note && <div data-testid="llm-config-note" style={{ marginTop: 8, fontSize: 11, color: palette.teal }}>{note}</div>}
      {loaded ? null : null}
    </SectionCard>
  );
}

function BusinessGlossaryCard({ activeConnectionId, schema }) {
  const [terms, setTerms] = useState([]);
  const [editingId, setEditingId] = useState(null);
  const [term, setTerm] = useState("");
  const [synonyms, setSynonyms] = useState("");
  const [selectedTable, setSelectedTable] = useState("");
  const [column, setColumn] = useState("");
  const [description, setDescription] = useState("");
  const [saving, setSaving] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [lastGenResult, setLastGenResult] = useState(null);

  const tableNames = schema ? Object.keys(schema) : [];
  const columnsForTable = schema?.[selectedTable]?.columns || [];

  const load = async () => {
    if (!activeConnectionId) return setTerms([]);
    setTerms(await api.listGlossaryTerms(activeConnectionId));
  };

  useEffect(() => { load(); }, [activeConnectionId]);
  useEffect(() => { if (tableNames.length && !selectedTable) setSelectedTable(tableNames[0]); }, [schema]);

  const resetForm = () => {
    setEditingId(null); setTerm(""); setSynonyms(""); setColumn(""); setDescription("");
  };

  const save = async () => {
    if (!term.trim() || !selectedTable || !activeConnectionId) return;
    setSaving(true);
    try {
      const payload = {
        connection_id: activeConnectionId, term: term.trim(),
        synonyms: synonyms.trim() || null, table_name: selectedTable,
        column_name: column || null, description: description.trim() || null,
      };
      if (editingId) await api.updateGlossaryTerm(editingId, payload);
      else await api.addGlossaryTerm(payload);
      resetForm();
      load();
    } finally {
      setSaving(false);
    }
  };

  const generate = async () => {
    setGenerating(true);
    try {
      const res = await api.generateGlossary(activeConnectionId);
      setLastGenResult(res);
      await load();
    } finally {
      setGenerating(false);
    }
  };

  const review = async (id, status) => {
    await api.reviewGlossaryTerm(id, status);
    load();
  };

  const suggested = terms.filter((t) => t.status === "suggested");
  const confirmed = terms.filter((t) => t.status !== "suggested" && t.status !== "rejected");
  const rejected = terms.filter((t) => t.status === "rejected");

  const TermRow = ({ t, showReview }) => (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", padding: "8px 0", borderBottom: `1px solid ${palette.border}` }}>
      <div>
        <div style={{ fontSize: 12.5, color: palette.textPrimary, fontFamily: "'JetBrains Mono', monospace" }}>
          "{t.term}" {t.synonyms && <span style={{ color: palette.textSecondary, fontFamily: "inherit", fontSize: 11 }}>({t.synonyms})</span>}
        </div>
        <div style={{ fontSize: 11, color: palette.textSecondary }}>
          → {t.table_name}{t.column_name ? `.${t.column_name}` : " (whole table)"} {t.description && `· ${t.description}`}
        </div>
      </div>
      <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
        {showReview ? (
          <>
            <PillButton tone="teal" onClick={() => review(t.id, "confirmed")}>Confirm</PillButton>
            <PillButton tone="danger" onClick={() => review(t.id, "rejected")}>Reject</PillButton>
          </>
        ) : (
          <>
            <PillButton onClick={() => {
              setEditingId(t.id); setTerm(t.term); setSynonyms(t.synonyms || "");
              setSelectedTable(t.table_name); setColumn(t.column_name || ""); setDescription(t.description || "");
            }}><Pencil size={11} /></PillButton>
            <PillButton tone="danger" onClick={async () => { await api.deleteGlossaryTerm(t.id); load(); }}><Trash2 size={11} /></PillButton>
          </>
        )}
      </div>
    </div>
  );

  return (
    <SectionCard
      title="Business Glossary"
      icon={<FileClock size={14} color={palette.amber} />}
      action={<PillButton tone="amber" onClick={generate} disabled={!activeConnectionId || generating}>{generating ? "Generating..." : "Auto-suggest terms"}</PillButton>}
    >
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 12 }}>
        Map business terms to real tables/columns — like "TPA" or "claim status". Add them manually,
        or use "Auto-suggest terms" to get AI suggestions for unclear or abbreviated column names —
        those also come here for review first, they never go live directly.
      </div>
      {!activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>Select a connection in the top bar first.</div>}
      {lastGenResult && <div style={{ fontSize: 11, color: palette.teal, marginBottom: 8 }}>{lastGenResult.new_suggestions} naye suggestions mile ({lastGenResult.total_candidates_found} total is baar).</div>}

      {activeConnectionId && (
        <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 14, background: palette.surfaceAlt }}>
          <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 10 }}>
            <input
              value={term}
              onChange={(e) => setTerm(e.target.value)}
              placeholder='Business term (e.g. "TPA")'
              style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}
            />
            <input
              value={synonyms}
              onChange={(e) => setSynonyms(e.target.value)}
              placeholder="Synonyms, comma-separated (optional)"
              style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}
            />
            <select value={selectedTable} onChange={(e) => { setSelectedTable(e.target.value); setColumn(""); }} style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
              {tableNames.length === 0 && <option value="">Select a connection with schema</option>}
              {tableNames.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
            <select value={column} onChange={(e) => setColumn(e.target.value)} style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
              <option value="">★ Whole table (no specific column)</option>
              {columnsForTable.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
            </select>
          </div>
          <input
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Short business-meaning note (optional) — shown to the LLM"
            style={{ width: "100%", boxSizing: "border-box", background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5, marginBottom: 10 }}
          />
          <div style={{ display: "flex", gap: 8 }}>
            <PillButton tone="amber" onClick={save} disabled={saving}>{saving ? "Saving..." : editingId ? "Update term" : "Add term"}</PillButton>
            {editingId && <PillButton onClick={resetForm}>Cancel</PillButton>}
          </div>
        </div>
      )}

      {suggested.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.amber, fontWeight: 600, margin: "8px 0 4px" }}>Review pending ({suggested.length})</div>
          {suggested.map((t) => <TermRow key={t.id} t={t} showReview />)}
        </>
      )}

      {confirmed.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.teal, fontWeight: 600, margin: "12px 0 4px" }}>Active ({confirmed.length})</div>
          {confirmed.map((t) => <TermRow key={t.id} t={t} showReview={false} />)}
        </>
      )}

      {rejected.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.textSecondary, fontWeight: 600, margin: "12px 0 4px" }}>Rejected ({rejected.length})</div>
          {rejected.map((t) => <TermRow key={t.id} t={t} showReview={false} />)}
        </>
      )}

      {terms.length === 0 && activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>No glossary terms yet — add one above or use auto-suggest.</div>}
    </SectionCard>
  );
}

function BusinessMetricsCard({ activeConnectionId, schema }) {
  const [metrics, setMetrics] = useState([]);
  const [editingId, setEditingId] = useState(null);
  const [name, setName] = useState("");
  const [synonyms, setSynonyms] = useState("");
  const [sqlExpression, setSqlExpression] = useState("");
  const [selectedTable, setSelectedTable] = useState("");
  const [description, setDescription] = useState("");
  const [saving, setSaving] = useState(false);

  const tableNames = schema ? Object.keys(schema) : [];

  const load = async () => {
    if (!activeConnectionId) return setMetrics([]);
    setMetrics(await api.listMetrics(activeConnectionId));
  };

  useEffect(() => { load(); }, [activeConnectionId]);

  const resetForm = () => {
    setEditingId(null); setName(""); setSynonyms(""); setSqlExpression(""); setSelectedTable(""); setDescription("");
  };

  const save = async () => {
    if (!name.trim() || !sqlExpression.trim() || !activeConnectionId) return;
    setSaving(true);
    try {
      const payload = {
        connection_id: activeConnectionId, name: name.trim(),
        synonyms: synonyms.trim() || null, sql_expression: sqlExpression.trim(),
        table_name: selectedTable || null, description: description.trim() || null,
      };
      if (editingId) await api.updateMetric(editingId, payload);
      else await api.addMetric(payload);
      resetForm();
      load();
    } finally {
      setSaving(false);
    }
  };

  const review = async (id, status) => {
    await api.reviewMetric(id, status);
    load();
  };

  const suggested = metrics.filter((m) => m.status === "suggested");
  const confirmed = metrics.filter((m) => m.status !== "suggested" && m.status !== "rejected");
  const rejected = metrics.filter((m) => m.status === "rejected");

  const MetricRow = ({ m, showReview }) => (
    <div data-testid="metric-row" style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", padding: "8px 0", borderBottom: `1px solid ${palette.border}` }}>
      <div>
        <div style={{ fontSize: 12.5, color: palette.textPrimary }}>
          {m.name} {m.synonyms && <span style={{ color: palette.textSecondary, fontSize: 11 }}>({m.synonyms})</span>}
        </div>
        <div style={{ fontSize: 11, color: palette.textSecondary, fontFamily: "'JetBrains Mono', monospace" }}>
          {m.sql_expression}
        </div>
        <div style={{ fontSize: 11, color: palette.textSecondary }}>
          {m.table_name ? `→ ${m.table_name}` : "→ (no single table)"} {m.description && `· ${m.description}`}
        </div>
      </div>
      <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
        {showReview ? (
          <>
            <PillButton tone="teal" onClick={() => review(m.id, "confirmed")}>Confirm</PillButton>
            <PillButton tone="danger" onClick={() => review(m.id, "rejected")}>Reject</PillButton>
          </>
        ) : (
          <>
            <PillButton onClick={() => {
              setEditingId(m.id); setName(m.name); setSynonyms(m.synonyms || "");
              setSqlExpression(m.sql_expression); setSelectedTable(m.table_name || ""); setDescription(m.description || "");
            }}><Pencil size={11} /></PillButton>
            <PillButton tone="danger" onClick={async () => { await api.deleteMetric(m.id); load(); }}><Trash2 size={11} /></PillButton>
          </>
        )}
      </div>
    </div>
  );

  return (
    <SectionCard
      title="Business Metrics"
      icon={<BarChart3 size={14} color={palette.amber} />}
    >
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 12 }}>
        Define canonical KPIs once — like "total revenue" = SUM(orders.total_amount). When a question
        references a metric, its exact formula is given to the LLM so it uses the agreed definition
        instead of guessing. The formula is only a prompt hint — the generated SQL is still validated
        and runs read-only, exactly like every other query.
      </div>
      {!activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>Select a connection in the top bar first.</div>}

      {activeConnectionId && (
        <div style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, marginBottom: 14, background: palette.surfaceAlt }}>
          <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 10 }}>
            <input
              data-testid="metric-name-input"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder='Metric name (e.g. "total revenue")'
              style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}
            />
            <input
              data-testid="metric-synonyms-input"
              value={synonyms}
              onChange={(e) => setSynonyms(e.target.value)}
              placeholder="Synonyms, comma-separated (optional)"
              style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}
            />
          </div>
          <input
            data-testid="metric-sql-input"
            value={sqlExpression}
            onChange={(e) => setSqlExpression(e.target.value)}
            placeholder="SQL formula (e.g. SUM(orders.total_amount))"
            style={{ width: "100%", boxSizing: "border-box", background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5, marginBottom: 10, fontFamily: "'JetBrains Mono', monospace" }}
          />
          <div className="qf-form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 10 }}>
            <select data-testid="metric-table-select" value={selectedTable} onChange={(e) => setSelectedTable(e.target.value)} style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}>
              <option value="">★ No single anchor table (multi-join)</option>
              {tableNames.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
            <input
              data-testid="metric-description-input"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Business-meaning note (optional)"
              style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5 }}
            />
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            <PillButton tone="amber" onClick={save} disabled={saving}><span data-testid="metric-save-button">{saving ? "Saving..." : editingId ? "Update metric" : "Add metric"}</span></PillButton>
            {editingId && <PillButton onClick={resetForm}>Cancel</PillButton>}
          </div>
        </div>
      )}

      {suggested.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.amber, fontWeight: 600, margin: "8px 0 4px" }}>Review pending ({suggested.length})</div>
          {suggested.map((m) => <MetricRow key={m.id} m={m} showReview />)}
        </>
      )}

      {confirmed.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.teal, fontWeight: 600, margin: "12px 0 4px" }}>Active ({confirmed.length})</div>
          {confirmed.map((m) => <MetricRow key={m.id} m={m} showReview={false} />)}
        </>
      )}

      {rejected.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.textSecondary, fontWeight: 600, margin: "12px 0 4px" }}>Rejected ({rejected.length})</div>
          {rejected.map((m) => <MetricRow key={m.id} m={m} showReview={false} />)}
        </>
      )}

      {metrics.length === 0 && activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>No metrics yet — add one above.</div>}
    </SectionCard>
  );
}

function RelationshipAnalyzerCard({ activeConnectionId }) {
  const [rels, setRels] = useState([]);
  const [analyzing, setAnalyzing] = useState(false);
  const [lastResult, setLastResult] = useState(null);

  const load = async () => {
    if (!activeConnectionId) return setRels([]);
    setRels(await api.listRelationships(activeConnectionId));
  };

  useEffect(() => { load(); }, [activeConnectionId]);

  const runAnalyze = async () => {
    setAnalyzing(true);
    try {
      const res = await api.analyzeRelationships(activeConnectionId);
      setLastResult(res);
      await load();
    } finally {
      setAnalyzing(false);
    }
  };

  const review = async (id, status) => {
    await api.reviewRelationship(id, status);
    load();
  };

  const suggested = rels.filter((r) => r.status === "suggested");
  const confirmed = rels.filter((r) => r.status === "confirmed");
  const rejected = rels.filter((r) => r.status === "rejected");

  const RelRow = ({ r, showActions }) => (
    <div style={{ padding: "8px 0", borderBottom: `1px solid ${palette.border}` }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <div style={{ fontSize: 12.5, color: palette.textPrimary, fontFamily: "'JetBrains Mono', monospace" }}>
          {r.from_table}.{r.from_column} → {r.to_table}.{r.to_column}
          <span style={{ marginLeft: 8, fontSize: 10, color: r.confidence === "high" ? palette.teal : palette.textSecondary }}>{r.confidence}</span>
        </div>
        {showActions && (
          <div style={{ display: "flex", gap: 6 }}>
            <PillButton tone="teal" onClick={() => review(r.id, "confirmed")}>Confirm</PillButton>
            <PillButton tone="danger" onClick={() => review(r.id, "rejected")}>Reject</PillButton>
          </div>
        )}
        {!showActions && (
          <PillButton onClick={() => review(r.id, "suggested")}>Undo</PillButton>
        )}
      </div>
      <div style={{ fontSize: 10.5, color: palette.textSecondary, marginTop: 2 }}>{r.reason}</div>
    </div>
  );

  return (
    <SectionCard
      title="Relationship Analyzer"
      icon={<FileClock size={14} color={palette.amber} />}
      action={<PillButton tone="amber" onClick={runAnalyze} disabled={!activeConnectionId || analyzing}>{analyzing ? "Analyzing..." : "Analyze schema"}</PillButton>}
    >
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 10 }}>
        Detects joins from column names where no foreign-key constraint is declared
        (very common in real-world databases). A relationship is only sent to the AI after you
        "Confirm" it — no unreviewed guess is ever used in a query.
      </div>
      {!activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>Select a connection in the top bar first.</div>}
      {lastResult && <div style={{ fontSize: 11, color: palette.teal, marginBottom: 8 }}>{lastResult.new_suggestions} naye suggestions mile ({lastResult.total_candidates_found} total candidates is baar).</div>}

      {suggested.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.amber, fontWeight: 600, margin: "8px 0 4px" }}>Review pending ({suggested.length})</div>
          {suggested.map((r) => <RelRow key={r.id} r={r} showActions />)}
        </>
      )}

      {confirmed.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.teal, fontWeight: 600, margin: "12px 0 4px" }}>Confirmed — active in prompts ({confirmed.length})</div>
          {confirmed.map((r) => <RelRow key={r.id} r={r} showActions={false} />)}
        </>
      )}

      {rejected.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.textSecondary, fontWeight: 600, margin: "12px 0 4px" }}>Rejected ({rejected.length})</div>
          {rejected.map((r) => <RelRow key={r.id} r={r} showActions={false} />)}
        </>
      )}

      {activeConnectionId && rels.length === 0 && (
        <div style={{ fontSize: 12, color: palette.textSecondary }}>No relationships analyzed yet — click "Analyze schema".</div>
      )}
    </SectionCard>
  );
}

function SemanticLayerCard({ activeConnectionId }) {
  const [descriptions, setDescriptions] = useState([]);
  const [generating, setGenerating] = useState(false);
  const [lastResult, setLastResult] = useState(null);
  const [editingId, setEditingId] = useState(null);
  const [editText, setEditText] = useState("");

  const load = async () => {
    if (!activeConnectionId) return setDescriptions([]);
    setDescriptions(await api.listTableDescriptions(activeConnectionId));
  };

  useEffect(() => { load(); }, [activeConnectionId]);

  const generate = async () => {
    setGenerating(true);
    try {
      const res = await api.generateTableDescriptions(activeConnectionId);
      setLastResult(res);
      await load();
    } finally {
      setGenerating(false);
    }
  };

  const review = async (id, status, description) => {
    await api.reviewTableDescription(id, status, description);
    setEditingId(null);
    load();
  };

  const suggested = descriptions.filter((d) => d.status === "suggested");
  const confirmed = descriptions.filter((d) => d.status === "confirmed");
  const rejected = descriptions.filter((d) => d.status === "rejected");

  const DescRow = ({ d, showReview }) => (
    <div style={{ padding: "8px 0", borderBottom: `1px solid ${palette.border}` }}>
      <div style={{ fontSize: 12.5, color: palette.textPrimary, fontFamily: "'JetBrains Mono', monospace", marginBottom: 3 }}>{d.table_name}</div>
      {editingId === d.id ? (
        <div style={{ display: "flex", gap: 6 }}>
          <input
            value={editText}
            onChange={(e) => setEditText(e.target.value)}
            style={{ flex: 1, background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "6px 8px", color: palette.textPrimary, fontSize: 12 }}
          />
          <PillButton tone="teal" onClick={() => review(d.id, "confirmed", editText)}>Save & confirm</PillButton>
        </div>
      ) : (
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 10 }}>
          <div style={{ fontSize: 11.5, color: palette.textSecondary, flex: 1 }}>{d.description}</div>
          <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
            {showReview ? (
              <>
                <PillButton onClick={() => { setEditingId(d.id); setEditText(d.description); }}><Pencil size={11} /></PillButton>
                <PillButton tone="teal" onClick={() => review(d.id, "confirmed")}>Confirm</PillButton>
                <PillButton tone="danger" onClick={() => review(d.id, "rejected")}>Reject</PillButton>
              </>
            ) : (
              <PillButton onClick={() => review(d.id, "suggested")}>Undo</PillButton>
            )}
          </div>
        </div>
      )}
    </div>
  );

  return (
    <SectionCard
      title="Semantic Layer"
      icon={<FileClock size={14} color={palette.amber} />}
      action={<PillButton tone="amber" onClick={generate} disabled={!activeConnectionId || generating}>{generating ? "Generating..." : "Generate table purposes"}</PillButton>}
    >
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 10 }}>
        A short business-purpose description for each table — so the AI knows what a table actually
        represents, not just its column names. Only "Confirm"ed descriptions are used at query time.
      </div>
      {!activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>Select a connection in the top bar first.</div>}
      {lastResult && <div style={{ fontSize: 11, color: palette.teal, marginBottom: 8 }}>{lastResult.new_suggestions} naye tables mile ({lastResult.total_candidates_found} total is baar).</div>}

      {suggested.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.amber, fontWeight: 600, margin: "8px 0 4px" }}>Review pending ({suggested.length})</div>
          {suggested.map((d) => <DescRow key={d.id} d={d} showReview />)}
        </>
      )}
      {confirmed.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.teal, fontWeight: 600, margin: "12px 0 4px" }}>Active ({confirmed.length})</div>
          {confirmed.map((d) => <DescRow key={d.id} d={d} showReview={false} />)}
        </>
      )}
      {rejected.length > 0 && (
        <>
          <div style={{ fontSize: 11, color: palette.textSecondary, fontWeight: 600, margin: "12px 0 4px" }}>Rejected ({rejected.length})</div>
          {rejected.map((d) => <DescRow key={d.id} d={d} showReview={false} />)}
        </>
      )}
      {activeConnectionId && descriptions.length === 0 && (
        <div style={{ fontSize: 12, color: palette.textSecondary }}>No descriptions yet — click "Generate table purposes".</div>
      )}
    </SectionCard>
  );
}

function SchemaProfilerCard({ activeConnectionId }) {
  const [profile, setProfile] = useState(null);
  const [profiling, setProfiling] = useState(false);
  const [includeSamples, setIncludeSamples] = useState(false);
  const [expandedTable, setExpandedTable] = useState(null);

  const load = async () => {
    if (!activeConnectionId) return setProfile(null);
    const res = await api.getSchemaProfile(activeConnectionId);
    setProfile(res.profiled ? res : null);
  };

  useEffect(() => { load(); }, [activeConnectionId]);

  const runProfile = async () => {
    setProfiling(true);
    try {
      await api.profileSchema(activeConnectionId, includeSamples);
      await load();
    } finally {
      setProfiling(false);
    }
  };

  const tableEntries = profile ? Object.entries(profile.tables) : [];
  const lookupCount = tableEntries.filter(([, t]) => t.is_lookup_table).length;

  return (
    <SectionCard
      title="Schema Profiler"
      icon={<FileClock size={14} color={palette.amber} />}
      action={<PillButton tone="amber" onClick={runProfile} disabled={!activeConnectionId || profiling}>{profiling ? "Profiling..." : "Profile schema"}</PillButton>}
    >
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 8 }}>
        Reads a small sample of each table (not a full scan) — null %, distinct values,
        and detects lookup/reference tables. This is an estimate, not exact.
      </div>
      <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11.5, color: palette.textSecondary, marginBottom: 10, cursor: "pointer" }}>
        <input type="checkbox" checked={includeSamples} onChange={(e) => setIncludeSamples(e.target.checked)} />
        Include sample values (sensitive-looking columns like password/salary/SSN are never included, even if this is on)
      </label>

      {!activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>Select a connection in the top bar first.</div>}
      {!profile && activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>No profile yet — click "Profile schema".</div>}

      {profile && (
        <>
          <div style={{ fontSize: 11, color: palette.teal, marginBottom: 8 }}>
            {tableEntries.length} tables profiled · {lookupCount} lookup/reference tables detected · last run {new Date(profile.profiled_at).toLocaleString()}
          </div>
          {tableEntries.map(([tableName, t]) => (
            <div key={tableName} style={{ borderBottom: `1px solid ${palette.border}`, padding: "6px 0" }}>
              <div
                onClick={() => setExpandedTable(expandedTable === tableName ? null : tableName)}
                style={{ display: "flex", justifyContent: "space-between", alignItems: "center", cursor: "pointer" }}
              >
                <span style={{ fontSize: 12.5, color: palette.textPrimary, fontFamily: "'JetBrains Mono', monospace" }}>
                  {tableName} {t.is_lookup_table && <span style={{ color: palette.teal, fontSize: 10 }}>· lookup table</span>}
                  {t.error && <span style={{ color: palette.danger, fontSize: 10 }}>· error</span>}
                </span>
                <span style={{ fontSize: 10.5, color: palette.textSecondary }}>{t.row_count_sampled ?? "?"} rows sampled</span>
              </div>
              {expandedTable === tableName && !t.error && (
                <div style={{ marginTop: 6, paddingLeft: 10 }}>
                  {Object.entries(t.columns || {}).map(([col, stats]) => (
                    <div key={col} style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 3 }}>
                      <span style={{ color: palette.textPrimary, fontFamily: "'JetBrains Mono', monospace" }}>{col}</span>
                      {" — "}{stats.null_pct_sampled}% null, {stats.distinct_count_sampled} distinct
                      {stats.sample_values && ` · e.g. ${stats.sample_values.slice(0, 3).join(", ")}`}
                    </div>
                  ))}
                </div>
              )}
              {expandedTable === tableName && t.error && (
                <div style={{ marginTop: 6, fontSize: 11, color: palette.danger }}>{t.error}</div>
              )}
            </div>
          ))}
        </>
      )}
    </SectionCard>
  );
}

function LearningStoreCard({ activeConnectionId }) {
  const [stats, setStats] = useState(null);
  const [negatives, setNegatives] = useState([]);
  const [showNegatives, setShowNegatives] = useState(false);

  const load = async () => {
    setStats(await api.getLearningStats(activeConnectionId));
  };

  useEffect(() => { load(); }, [activeConnectionId]);

  const loadNegatives = async () => {
    setNegatives(await api.getNegativeExamples(activeConnectionId));
    setShowNegatives(true);
  };

  const exportData = async () => {
    const data = await api.exportLearningData(activeConnectionId);
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "learning_store_export.json";
    a.click();
  };

  return (
    <SectionCard
      title="Learning Store"
      icon={<FileClock size={14} color={palette.amber} />}
      action={<PillButton tone="amber" onClick={exportData}><Download size={11} /> Export</PillButton>}
    >
      <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 10 }}>
        User feedback (👍/👎) is collected here — 👎 corrections help improve the prompt and glossary
        later. Nothing is applied automatically; it is only for review.
      </div>
      {stats && (
        <div style={{ display: "flex", gap: 16, marginBottom: 10, fontSize: 12 }}>
          <div><span style={{ color: palette.teal, fontWeight: 600 }}>{stats.positive_feedback}</span> <span style={{ color: palette.textSecondary }}>👍</span></div>
          <div><span style={{ color: palette.danger, fontWeight: 600 }}>{stats.negative_feedback}</span> <span style={{ color: palette.textSecondary }}>👎</span></div>
          <div><span style={{ color: palette.textPrimary, fontWeight: 600 }}>{stats.negative_with_correction}</span> <span style={{ color: palette.textSecondary }}>with correction</span></div>
          <div><span style={{ color: palette.textSecondary }}>{stats.no_feedback} no feedback</span></div>
        </div>
      )}
      {!showNegatives && <PillButton onClick={loadNegatives}>View 👎 worklist</PillButton>}
      {showNegatives && negatives.map((n, i) => (
        <div key={i} style={{ padding: "8px 0", borderBottom: `1px solid ${palette.border}`, fontSize: 11.5 }}>
          <div style={{ color: palette.textPrimary }}>{n.question}</div>
          <div style={{ color: palette.textSecondary, fontFamily: "'JetBrains Mono', monospace", fontSize: 10.5, marginTop: 2 }}>generated: {n.generated_sql}</div>
          {n.corrected_sql && <div style={{ color: palette.teal, fontFamily: "'JetBrains Mono', monospace", fontSize: 10.5, marginTop: 2 }}>corrected: {n.corrected_sql}</div>}
        </div>
      ))}
      {showNegatives && negatives.length === 0 && <div style={{ fontSize: 12, color: palette.textSecondary }}>No 👎 feedback yet.</div>}
    </SectionCard>
  );
}

function OrganizationRow({ org, onUpdated }) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(org.name);
  const [saving, setSaving] = useState(false);

  const saveName = async () => {
    if (!name.trim()) return;
    setSaving(true);
    try {
      await api.updateOrganization(org.id, { name: name.trim() });
      setEditing(false);
      onUpdated();
    } finally {
      setSaving(false);
    }
  };

  return (
    <tr style={{ borderBottom: `1px solid ${palette.border}` }}>
      <td style={{ padding: "9px 10px" }}>
        {editing ? (
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              style={{ width: 140, background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "5px 8px", color: palette.textPrimary, fontSize: 12 }}
            />
            <PillButton tone="amber" onClick={saveName}>{saving ? "..." : "Save"}</PillButton>
            <PillButton onClick={() => { setEditing(false); setName(org.name); }}>Cancel</PillButton>
          </div>
        ) : (
          <>
            <div style={{ fontSize: 12.5, color: palette.textPrimary, display: "flex", alignItems: "center", gap: 6 }}>
              {org.name}
              <span onClick={() => setEditing(true)} style={{ cursor: "pointer", color: palette.textSecondary, display: "inline-flex" }}><Pencil size={11} /></span>
            </div>
            <div style={{ fontSize: 10.5, color: palette.textSecondary }}>{org.slug}</div>
          </>
        )}
      </td>
      <td style={{ padding: "9px 10px", fontSize: 10.5, color: palette.textSecondary }}>
        {org.whatsapp_number || "no WhatsApp number set"} {org.plan && `· plan: ${org.plan}`}
      </td>
      <td style={{ padding: "9px 10px" }}>
        <PillButton
          tone={org.is_active ? "default" : "amber"}
          onClick={async () => { await api.updateOrganization(org.id, { is_active: !org.is_active }); onUpdated(); }}
        >
          {org.is_active ? "Active" : "Disabled"}
        </PillButton>
      </td>
      <td style={{ padding: "9px 10px", textAlign: "right" }}>
        <PillButton
          tone="danger"
          onClick={async () => {
            if (!confirm(`Delete organization "${org.name}"? It can only be deleted when it has no users or connections.`)) return;
            try {
              await api.deleteOrganization(org.id);
              onUpdated();
            } catch (e) {
              alert(e.message);
            }
          }}
        >
          <Trash2 size={11} />
        </PillButton>
      </td>
    </tr>
  );
}

// Lightweight guided setup nudge for a brand-new admin — reuses data other
// cards already fetch independently (relationships/glossary are per-
// connection, so this makes its own small read-only calls rather than lifting
// that state up). Purely a nudge: never blocks anything, dismissible, and
// hides itself once every step is done or the admin dismisses it.
function OnboardingChecklist({ connections, activeConnectionId, onAddConnection }) {
  const [relCount, setRelCount] = useState(null);
  const [glossaryCount, setGlossaryCount] = useState(null);
  const [dismissed, setDismissed] = useState(() => localStorage.getItem("qf_onboarding_dismissed") === "1");

  useEffect(() => {
    let cancelled = false;
    if (!activeConnectionId) { setRelCount(0); setGlossaryCount(0); return; }
    (async () => {
      try {
        const [rels, terms] = await Promise.all([
          api.listRelationships(activeConnectionId),
          api.listGlossaryTerms(activeConnectionId),
        ]);
        if (!cancelled) { setRelCount(rels.length); setGlossaryCount(terms.length); }
      } catch {
        if (!cancelled) { setRelCount(0); setGlossaryCount(0); }
      }
    })();
    return () => { cancelled = true; };
  }, [activeConnectionId]);

  if (dismissed) return null;

  const hasConnection = connections.length > 0;
  const hasRelationships = (relCount || 0) > 0;
  const hasGlossary = (glossaryCount || 0) > 0;
  if (hasConnection && hasRelationships && hasGlossary) return null;

  const scrollTo = (id) => document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });

  const steps = [
    { done: hasConnection, label: "Connect your database", onGo: onAddConnection },
    { done: hasRelationships, label: "Analyze table relationships (free, no LLM call)", onGo: () => scrollTo("onboard-relationships"), disabled: !hasConnection },
    { done: hasGlossary, label: "Build your business glossary", onGo: () => scrollTo("onboard-glossary"), disabled: !hasConnection },
  ];

  return (
    <SectionCard
      title="Get started"
      icon={<Sparkles size={14} color={palette.amber} />}
      action={
        <button
          onClick={() => { localStorage.setItem("qf_onboarding_dismissed", "1"); setDismissed(true); }}
          style={{ background: "transparent", border: "none", color: palette.textSecondary, fontSize: 11, cursor: "pointer" }}
        >
          Dismiss
        </button>
      }
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 9 }}>
        {steps.map((s, i) => (
          <div key={i} style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12.5, color: s.done ? palette.textSecondary : palette.textPrimary }}>
              {s.done ? <CheckCircle2 size={14} color={palette.teal} /> : <Circle size={14} color={palette.textSecondary} />}
              <span style={{ textDecoration: s.done ? "line-through" : "none" }}>{s.label}</span>
            </div>
            {!s.done && (
              <PillButton tone="amber" disabled={s.disabled} onClick={s.onGo}>Go</PillButton>
            )}
          </div>
        ))}
      </div>
    </SectionCard>
  );
}

function AdminView({ connections, refreshConnections, activeConnectionId, activeSchema, voiceEnabled, setVoiceEnabled, currentUser }) {
  const [showAddConn, setShowAddConn] = useState(false);
  const [showAddUser, setShowAddUser] = useState(false);
  const [organizations, setOrganizations] = useState([]);
  const [showAddOrg, setShowAddOrg] = useState(false);
  const [whatsAppMappings, setWhatsAppMappings] = useState([]);
  const [newWhatsAppSender, setNewWhatsAppSender] = useState("");
  const [newWhatsAppUserId, setNewWhatsAppUserId] = useState("");
  const [whatsAppUserSearch, setWhatsAppUserSearch] = useState("");
  const [whatsAppMessage, setWhatsAppMessage] = useState("");
  const [editingConnId, setEditingConnId] = useState(null);
  const [showAddRule, setShowAddRule] = useState(false);
  const [editingRule, setEditingRule] = useState(null);
  const [showAddMap, setShowAddMap] = useState(false);
  const [editingMap, setEditingMap] = useState(null);
  const [rules, setRules] = useState([]);
  const [identityMaps, setIdentityMaps] = useState([]);
  const [users, setUsers] = useState([]);
  const [auditLog, setAuditLog] = useState([]);
  const [auditOrgFilter, setAuditOrgFilter] = useState("");
  const [connOrgFilter, setConnOrgFilter] = useState("");
  const [captureAll, setCaptureAll] = useState(false);
  const [expandedAudit, setExpandedAudit] = useState({});
  const [llmCallsById, setLlmCallsById] = useState({});
  const [testResults, setTestResults] = useState({});
  const [deleteConnTarget, setDeleteConnTarget] = useState(null);
  const [deleteConnInput, setDeleteConnInput] = useState("");
  const [deleteConnError, setDeleteConnError] = useState("");
  const [deleteConnBusy, setDeleteConnBusy] = useState(false);

  async function confirmDeleteConnection() {
    if (!deleteConnTarget || deleteConnInput !== deleteConnTarget.name) return;
    setDeleteConnBusy(true);
    setDeleteConnError("");
    try {
      await api.deleteConnection(deleteConnTarget.id);
      setDeleteConnTarget(null);
      setDeleteConnInput("");
      await loadConnections();
    } catch (e) {
      setDeleteConnError(e.message);
    } finally {
      setDeleteConnBusy(false);
    }
  }

  const loadRules = async () => {
    if (!activeConnectionId) return setRules([]);
    setRules(await api.listRules(activeConnectionId));
  };
  const filteredWhatsAppUsers = users.filter((u) => {
    const q = whatsAppUserSearch.trim().toLowerCase();
    if (!q) return true;
    return `${u.name || ""} ${u.email || ""} ${u.group || ""}`.toLowerCase().includes(q);
  });
  const orgById = Object.fromEntries(organizations.map((o) => [o.id, o.name]));
  const loadWhatsAppMappings = async () => {
    try {
      setWhatsAppMappings(await api.getWhatsAppMappings());
    } catch (err) {
      setWhatsAppMessage(err.message || "Failed to load WhatsApp mappings");
    }
  };
  const loadIdentityMaps = async () => {
    if (!activeConnectionId) return setIdentityMaps([]);
    setIdentityMaps(await api.listIdentityMaps(activeConnectionId));
  };
  const loadUsers = async () => setUsers(await api.listUsers());
  const loadAuditLog = async () => {
    const orgId = isSuperAdminUser(currentUser) && auditOrgFilter ? Number(auditOrgFilter) : undefined;
    const res = await api.getAuditLog(orgId);
    // /audit-log now returns { items, pagination }; tolerate an older array shape.
    setAuditLog(Array.isArray(res) ? res : res.items || []);
  };
  const loadCaptureAll = async () => {
    if (!isSuperAdminUser(currentUser)) return;
    try {
      const res = await api.getCaptureAllLlmCalls();
      setCaptureAll(!!res.enabled);
    } catch { /* not a super_admin — ignore */ }
  };
  const toggleCaptureAll = async () => {
    const next = !captureAll;
    await api.setCaptureAllLlmCalls(next);
    setCaptureAll(next);
  };
  const toggleAuditExpand = async (queryLogId) => {
    const isOpen = !!expandedAudit[queryLogId];
    setExpandedAudit((m) => ({ ...m, [queryLogId]: !isOpen }));
    if (!isOpen && queryLogId != null && !llmCallsById[queryLogId]) {
      try {
        const res = await api.getLlmCalls(queryLogId);
        setLlmCallsById((m) => ({ ...m, [queryLogId]: res.calls || [] }));
      } catch (err) {
        setLlmCallsById((m) => ({ ...m, [queryLogId]: [] }));
      }
    }
  };
  const loadOrganizations = async () => {
    if (!isSuperAdminUser(currentUser)) return;
    try {
      setOrganizations(await api.listOrganizations());
    } catch { /* not a super_admin, or backend doesn't have it yet — ignore */ }
  };

  useEffect(() => {
    loadRules();
    loadIdentityMaps();
    loadUsers();
    loadAuditLog();
    loadWhatsAppMappings();
    loadOrganizations();
    loadCaptureAll();
  }, [activeConnectionId]);

  // Reload the audit log when the super_admin changes the org filter.
  useEffect(() => {
    loadAuditLog();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [auditOrgFilter]);

  // Re-loads with whatever organization is currently picked in the org-switcher
  // below — only meaningful for super_admin (see refreshConnections/api.listConnections);
  // for org_admin/member this is just a plain reload of their own org.
  const loadConnections = () => refreshConnections(connOrgFilter ? Number(connOrgFilter) : undefined);

  const testConn = async (id) => {
    const res = await api.testConnection(id);
    setTestResults({ ...testResults, [id]: res });
    loadConnections();
  };

  const togglePrivacy = async (c) => {
    await api.updateConnectionPrivacySettings(c.id, !c.send_result_rows_to_llm);
    loadConnections();
  };

  return (
    <div className="qf-admin-pad" style={{ flex: 1, overflowY: "auto", padding: "24px 28px" }}>
      <div style={{ maxWidth: 860, margin: "0 auto" }}>
        <div style={{ fontSize: 18, fontWeight: 600, color: palette.textPrimary, marginBottom: 2, fontFamily: "'JetBrains Mono', monospace" }}>Admin</div>
        <div style={{ fontSize: 12.5, color: palette.textSecondary, marginBottom: 20 }}>Connections, users and rules — all from here, live.</div>

        <OnboardingChecklist connections={connections} activeConnectionId={activeConnectionId} onAddConnection={() => setShowAddConn(true)} />

        <SectionCard title="Features" icon={<Mic size={14} color={palette.amber} />}>
          <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12.5, color: palette.textPrimary, cursor: "pointer" }}>
            <input
              data-testid="voice-toggle"
              type="checkbox"
              checked={voiceEnabled}
              onChange={async (e) => {
                const next = e.target.checked;
                setVoiceEnabled(next);
                try { await api.updateVoiceSetting(next); } catch { setVoiceEnabled(!next); }
              }}
            />
            Voice input (mic) — show all users the option to ask by speaking in chat
          </label>
          <div style={{ fontSize: 10.5, color: palette.textSecondary, marginTop: 4 }}>
            Turn off to hide the mic button. (Uses the browser's own speech-to-text — audio never goes to our server.)
          </div>
        </SectionCard>

        <SectionCard title="Connections" icon={<Database size={14} color={palette.amber} />} action={<PillButton tone="amber" onClick={() => setShowAddConn(!showAddConn)}><span data-testid="toggle-add-connection"><Plus size={12} /> Add connection</span></PillButton>}>
          {isSuperAdminUser(currentUser) && (
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10, flexWrap: "wrap" }}>
              <select
                data-testid="connections-org-filter"
                value={connOrgFilter}
                onChange={(e) => setConnOrgFilter(e.target.value)}
                style={{ fontSize: 11, padding: "4px 8px", background: palette.inputBg, color: palette.textPrimary, border: `1px solid ${palette.border}`, borderRadius: 6 }}
              >
                <option value="">Pick an organization…</option>
                {organizations.map((o) => (
                  <option key={o.id} value={o.id}>{o.name}</option>
                ))}
              </select>
              <PillButton tone="amber" onClick={loadConnections} disabled={!connOrgFilter}>
                <span data-testid="load-org-connections">Load connections</span>
              </PillButton>
              <span style={{ fontSize: 10.5, color: palette.textSecondary }}>
                Nothing loads across every organization at once — pick one to view its connections.
              </span>
            </div>
          )}
          {showAddConn && <AddConnectionForm onSaved={() => { setShowAddConn(false); loadConnections(); }} onCancel={() => setShowAddConn(false)} />}
          {connections.length === 0 && (
            <div style={{ fontSize: 12, color: palette.textSecondary }}>
              {isSuperAdminUser(currentUser)
                ? "No connections loaded — pick an organization above and click \"Load connections\"."
                : "No connections yet — add one above."}
            </div>
          )}
          {connections.map((c) => (
            editingConnId === c.id ? (
              <AddConnectionForm
                key={c.id}
                editingConnection={c}
                onSaved={() => { setEditingConnId(null); loadConnections(); }}
                onCancel={() => setEditingConnId(null)}
              />
            ) : (
            <div key={c.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "9px 0", borderBottom: `1px solid ${palette.border}` }}>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <Circle size={7} fill={c.status === "connected" ? palette.teal : palette.danger} color={c.status === "connected" ? palette.teal : palette.danger} />
                <div>
                  <div style={{ fontSize: 12.5, color: palette.textPrimary, fontFamily: "'JetBrains Mono', monospace" }}>{c.name}</div>
                  <div style={{ fontSize: 10.5, color: palette.textSecondary }}>
                    {c.db_type} {testResults[c.id] && `· ${testResults[c.id].message}`}
                    {c.access_groups && c.access_groups.length > 0
                      ? <span style={{ color: palette.teal }}> · only: {c.access_groups.join(", ")}</span>
                      : <span> · all users</span>}
                    {!c.send_result_rows_to_llm && <span style={{ color: palette.amber }}> · result rows NOT sent to LLM</span>}
                  </div>
                </div>
              </div>
              <div style={{ display: "flex", gap: 6 }}>
                <PillButton onClick={() => togglePrivacy(c)} tone={c.send_result_rows_to_llm ? "default" : "amber"}>
                  {c.send_result_rows_to_llm ? "Rows -> LLM: on" : "Rows -> LLM: off"}
                </PillButton>
                <PillButton onClick={() => testConn(c.id)}>Test</PillButton>
                <PillButton onClick={() => { setShowAddConn(false); setEditingConnId(c.id); }}><Pencil size={11} /></PillButton>
                <PillButton data-testid="delete-connection-button" tone="danger" onClick={() => { setDeleteConnTarget(c); setDeleteConnInput(""); setDeleteConnError(""); }}><Trash2 size={11} /></PillButton>
              </div>
            </div>
            )
          ))}
        </SectionCard>

        <SectionCard title="Users & Roles" icon={<Users size={14} color={palette.amber} />} action={<PillButton tone="amber" onClick={() => setShowAddUser(!showAddUser)}><Plus size={12} /> Add user</PillButton>}>
          <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 10 }}>
            {isSuperAdminUser(currentUser)
              ? "A super admin can create an admin or member for any organization (pick it from the dropdown) — or that organization's own org_admin can create them."
              : "You can give a user any role name — \"hr\", \"account\", \"finance\" — not just \"admin\"/\"user\". Access Rules use this role name to set restrictions. The \"member\"/\"org_admin\" dropdown decides whether the user is an admin of their organization."}
          </div>
          {showAddUser && (
            <AddUserForm
              canGrantOrgAdmin={isOrgAdminUser(currentUser)}
              isSuperAdmin={isSuperAdminUser(currentUser)}
              organizations={organizations}
              onSaved={loadUsers}
              onCancel={() => setShowAddUser(false)}
            />
          )}
          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse" }}>
              <thead>
                <tr style={{ borderBottom: `1px solid ${palette.border}` }}>
                  <th style={{ textAlign: "left", padding: "6px 10px", fontSize: 10.5, color: palette.textSecondary, fontWeight: 500 }}>User</th>
                  {isSuperAdminUser(currentUser) && <th style={{ textAlign: "left", padding: "6px 10px", fontSize: 10.5, color: palette.textSecondary, fontWeight: 500 }}>Organization</th>}
                  <th style={{ textAlign: "left", padding: "6px 10px", fontSize: 10.5, color: palette.textSecondary, fontWeight: 500 }}>Group</th>
                  <th style={{ textAlign: "left", padding: "6px 10px", fontSize: 10.5, color: palette.textSecondary, fontWeight: 500 }}>Role</th>
                  <th style={{ textAlign: "left", padding: "6px 10px", fontSize: 10.5, color: palette.textSecondary, fontWeight: 500 }}>Status</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {users.map((u) => (
                  <UserRoleRow
                    key={u.id}
                    user={u}
                    canGrantOrgAdmin={isOrgAdminUser(currentUser)}
                    onUpdated={loadUsers}
                    orgName={orgById[u.organization_id]}
                    showOrgColumn={isSuperAdminUser(currentUser)}
                    currentUserId={currentUser.id}
                    currentUserRole={currentUser.role}
                  />
                ))}
              </tbody>
            </table>
          </div>
        </SectionCard>

        {isSuperAdminUser(currentUser) && (
          <SectionCard title="Organizations" icon={<Database size={14} color={palette.amber} />} action={<PillButton tone="amber" onClick={() => setShowAddOrg(!showAddOrg)}><Plus size={12} /> Add organization</PillButton>}>
            <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 10 }}>
              Each company is its own organization — its users, connections, and data stay completely separate from others. Only you (super_admin) can manage them all.
            </div>
            {showAddOrg && <AddOrganizationForm onSaved={loadOrganizations} onCancel={() => setShowAddOrg(false)} />}
            <div style={{ overflowX: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr style={{ borderBottom: `1px solid ${palette.border}` }}>
                    <th style={{ textAlign: "left", padding: "6px 10px", fontSize: 10.5, color: palette.textSecondary, fontWeight: 500 }}>Organization</th>
                    <th style={{ textAlign: "left", padding: "6px 10px", fontSize: 10.5, color: palette.textSecondary, fontWeight: 500 }}>WhatsApp / plan</th>
                    <th style={{ textAlign: "left", padding: "6px 10px", fontSize: 10.5, color: palette.textSecondary, fontWeight: 500 }}>Status</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {organizations.map((o) => (
                    <OrganizationRow key={o.id} org={o} onUpdated={loadOrganizations} />
                  ))}
                </tbody>
              </table>
            </div>
          </SectionCard>
        )}

        <SectionCard title="WhatsApp user mapping" icon={<MessageSquare size={14} color={palette.amber} />}>
          <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 10 }}>
            Link each WhatsApp number to an existing Talk-to-SQL user. This lets several numbers work with different users.
          </div>
          {whatsAppMessage && <div style={{ fontSize: 11, color: palette.amber, marginBottom: 8 }}>{whatsAppMessage}</div>}
          <div style={{ display: "flex", gap: 8, marginBottom: 8, flexWrap: "wrap" }}>
            <input
              value={newWhatsAppSender}
              onChange={(e) => setNewWhatsAppSender(e.target.value)}
              placeholder="whatsapp:+15551234567"
              style={{ flex: "1 1 180px", background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 8px", color: palette.textPrimary, fontSize: 12 }}
            />
            <div style={{ minWidth: 230, display: "flex", flexDirection: "column", gap: 6 }}>
              <input
                value={whatsAppUserSearch}
                onChange={(e) => {
                  setWhatsAppUserSearch(e.target.value);
                  if (!e.target.value) setNewWhatsAppUserId("");
                }}
                placeholder="Search user by name/email"
                style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 8px", color: palette.textPrimary, fontSize: 12 }}
              />
              {(whatsAppUserSearch || newWhatsAppUserId) && (
                <div style={{ maxHeight: 120, overflowY: "auto", border: `1px solid ${palette.border}`, borderRadius: 6, padding: "4px 0", background: palette.surface }}>
                  {filteredWhatsAppUsers.length === 0 && <div style={{ fontSize: 11, color: palette.textSecondary, padding: "4px 8px" }}>No matching users</div>}
                  {filteredWhatsAppUsers.map((u) => (
                    <button
                      key={u.id}
                      onClick={() => {
                        setNewWhatsAppUserId(String(u.id));
                        setWhatsAppUserSearch(`${u.name} (${u.email})`);
                      }}
                      style={{ display: "block", width: "100%", textAlign: "left", padding: "6px 8px", background: newWhatsAppUserId === String(u.id) ? palette.surfaceAlt : "transparent", color: palette.textPrimary, border: "none", cursor: "pointer", fontSize: 11 }}
                    >
                      {u.name} ({u.email})
                    </button>
                  ))}
                </div>
              )}
            </div>
            <PillButton
              tone="amber"
              onClick={async () => {
                if (!newWhatsAppSender || !newWhatsAppUserId) {
                  setWhatsAppMessage("Both sender and user are required.");
                  return;
                }
                try {
                  await api.createWhatsAppMapping({ sender: newWhatsAppSender, user_id: Number(newWhatsAppUserId) });
                  setNewWhatsAppSender("");
                  setNewWhatsAppUserId("");
                  setWhatsAppUserSearch("");
                  setWhatsAppMessage("Mapping saved.");
                  loadWhatsAppMappings();
                } catch (err) {
                  setWhatsAppMessage(err.message || "Failed to save mapping");
                }
              }}
            >
              <Plus size={11} /> Save
            </PillButton>
          </div>
          {whatsAppMappings.length === 0 && <div style={{ fontSize: 12, color: palette.textSecondary }}>No WhatsApp mappings yet.</div>}
          {whatsAppMappings.length > 0 && (
            <div style={{ overflowX: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                <thead>
                  <tr style={{ color: palette.textSecondary }}>
                    <th style={{ textAlign: "left", padding: "6px 8px", borderBottom: `1px solid ${palette.border}` }}>Sender</th>
                    <th style={{ textAlign: "left", padding: "6px 8px", borderBottom: `1px solid ${palette.border}` }}>Linked user</th>
                    <th style={{ width: 40, padding: "6px 8px", borderBottom: `1px solid ${palette.border}` }}></th>
                  </tr>
                </thead>
                <tbody>
                  {whatsAppMappings.map((m) => (
                    <tr key={m.sender}>
                      <td style={{ padding: "8px", color: palette.textPrimary, borderBottom: `1px solid ${palette.border}` }}>{m.sender}</td>
                      <td style={{ padding: "8px", color: palette.textSecondary, borderBottom: `1px solid ${palette.border}` }}>{m.user_name ? `${m.user_name} (${m.user_email})` : `user #${m.user_id}`}</td>
                      <td style={{ padding: "8px", borderBottom: `1px solid ${palette.border}` }}>
                        <PillButton tone="danger" onClick={async () => { try { await api.deleteWhatsAppMapping(m.sender); setWhatsAppMessage("Mapping deleted."); loadWhatsAppMappings(); } catch (err) { setWhatsAppMessage(err.message || "Failed to delete mapping"); } }}><Trash2 size={11} /></PillButton>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </SectionCard>

        <SectionCard title="Model Settings" icon={<Cpu size={14} color={palette.amber} />}>
          {models.map((m) => (
            <div key={m.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "9px 0", borderBottom: `1px solid ${palette.border}`, opacity: m.provider === "Groq" ? 1 : 0.5 }}>
              <div style={{ fontSize: 12.5, color: palette.textPrimary }}>{m.name} <span style={{ color: palette.textSecondary, fontWeight: 400 }}>· {m.provider}</span></div>
              <span style={{ fontSize: 10.5, color: m.provider === "Groq" ? palette.teal : palette.textSecondary }}>{m.provider === "Groq" ? "live" : "not connected"}</span>
            </div>
          ))}
          <div style={{ marginTop: 10, fontSize: 11, color: palette.textSecondary, display: "flex", alignItems: "center", gap: 5 }}>
            <Lock size={10} /> API keys are set via .env for now — key management UI is a Phase 2 item.
          </div>
        </SectionCard>

        <LlmConfigCard />

        <SqlPromptCard />

        <SectionCard title="Access Rules" icon={<ShieldCheck size={14} color={palette.amber} />} action={<PillButton tone="amber" onClick={() => { setEditingRule(null); setShowAddRule(!showAddRule); }} disabled={!activeConnectionId}><Plus size={12} /> Add rule</PillButton>}>
          {!activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>Select a connection in the top bar first.</div>}
          {(showAddRule || editingRule) && activeConnectionId && (
            <AddRuleForm
              connectionId={activeConnectionId}
              knownGroups={[...new Set(users.map((u) => u.group))]}
              schema={activeSchema}
              editingRule={editingRule}
              onSaved={() => { setShowAddRule(false); setEditingRule(null); loadRules(); }}
              onCancel={() => { setShowAddRule(false); setEditingRule(null); }}
            />
          )}
          {rules.map((r) => (
            <div key={r.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "9px 0", borderBottom: `1px solid ${palette.border}` }}>
              <div style={{ fontSize: 12.5, color: palette.textPrimary, fontFamily: "'JetBrains Mono', monospace" }}>{r.table}{r.column !== "*" ? `.${r.column}` : ""}</div>
              <div style={{ fontSize: 11.5, color: palette.textSecondary }}>{r.rule_type === "block" ? (r.column === "*" ? "Whole table blocked" : "Column blocked") : `Own row (${r.owner_column})`} · {r.group}</div>
              <div style={{ display: "flex", gap: 6 }}>
                <PillButton onClick={() => { setShowAddRule(false); setEditingRule(r); }}><Pencil size={11} /></PillButton>
                <PillButton tone="danger" onClick={async () => { await api.deleteRule(r.id); loadRules(); }}><Trash2 size={11} /></PillButton>
              </div>
            </div>
          ))}
        </SectionCard>

        <SectionCard title="User Identity Mapping" icon={<Users size={14} color={palette.amber} />} action={<PillButton tone="amber" onClick={() => { setEditingMap(null); setShowAddMap(!showAddMap); }} disabled={!activeConnectionId}><Plus size={12} /> Add mapping</PillButton>}>
          {!activeConnectionId && <div style={{ fontSize: 12, color: palette.textSecondary }}>Select a connection in the top bar first.</div>}
          <div style={{ fontSize: 11, color: palette.textSecondary, marginBottom: 10 }}>
            Links an app user to their row in the client database — required for any "Own row only" rule to work (e.g. "meri salary" only works once Fatima is mapped to employees.email = fatima@company.sa).
          </div>
          {(showAddMap || editingMap) && activeConnectionId && (
            <AddIdentityMapForm
              connectionId={activeConnectionId}
              users={users}
              schema={activeSchema}
              editingMap={editingMap}
              onSaved={() => { setShowAddMap(false); setEditingMap(null); loadIdentityMaps(); }}
              onCancel={() => { setShowAddMap(false); setEditingMap(null); }}
            />
          )}
          {identityMaps.map((m) => (
            <div key={m.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "9px 0", borderBottom: `1px solid ${palette.border}` }}>
              <div style={{ fontSize: 12.5, color: palette.textPrimary }}>{m.user_name}</div>
              <div style={{ fontSize: 11.5, color: palette.textSecondary, fontFamily: "'JetBrains Mono', monospace" }}>{m.table_name}.{m.match_column} = {m.match_value}</div>
              <div style={{ display: "flex", gap: 6 }}>
                <PillButton onClick={() => { setShowAddMap(false); setEditingMap(m); }}><Pencil size={11} /></PillButton>
                <PillButton tone="danger" onClick={async () => { await api.deleteIdentityMap(m.id); loadIdentityMaps(); }}><Trash2 size={11} /></PillButton>
              </div>
            </div>
          ))}
        </SectionCard>

        <RoleCapabilitiesCard activeConnectionId={activeConnectionId} knownGroups={[...new Set(users.map((u) => u.group))]} schema={activeSchema} />

        <LearningStoreCard activeConnectionId={activeConnectionId} />

        <SchemaProfilerCard activeConnectionId={activeConnectionId} />

        <SemanticLayerCard activeConnectionId={activeConnectionId} />

        <div id="onboard-relationships">
          <RelationshipAnalyzerCard activeConnectionId={activeConnectionId} />
        </div>

        <div id="onboard-glossary">
          <BusinessGlossaryCard activeConnectionId={activeConnectionId} schema={activeSchema} />
        </div>

        <BusinessMetricsCard activeConnectionId={activeConnectionId} schema={activeSchema} />

        <UserOverridesCard activeConnectionId={activeConnectionId} users={users} schema={activeSchema} />

        <SectionCard title="Cache" icon={<SlidersHorizontal size={14} color={palette.amber} />}>
          <PillButton tone="danger" onClick={async () => { await api.clearCache(activeConnectionId); alert("Cache cleared"); }}><Trash2 size={11} /> Clear cache{activeConnectionId ? " for this connection" : " (all)"}</PillButton>
        </SectionCard>

        <SectionCard title="Audit Log" icon={<FileClock size={14} color={palette.amber} />}>
          {isSuperAdminUser(currentUser) && (
            <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 10, flexWrap: "wrap" }}>
              <select
                value={auditOrgFilter}
                onChange={(e) => setAuditOrgFilter(e.target.value)}
                style={{ fontSize: 11, padding: "4px 8px", background: palette.inputBg, color: palette.textPrimary, border: `1px solid ${palette.border}`, borderRadius: 6 }}
              >
                <option value="">All organizations</option>
                {organizations.map((o) => (
                  <option key={o.id} value={o.id}>{o.name}</option>
                ))}
              </select>
              <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11, color: palette.textSecondary }}>
                <input type="checkbox" checked={captureAll} onChange={toggleCaptureAll} />
                Capture all LLM prompts/responses (retain past grace window)
              </label>
            </div>
          )}
          {auditLog.length === 0 && <div style={{ fontSize: 12, color: palette.textSecondary }}>No queries logged yet.</div>}
          {auditLog.map((l, i) => (
            <div key={l.query_log_id ?? i} style={{ padding: "8px 0", borderBottom: `1px solid ${palette.border}`, fontSize: 12 }}>
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: palette.textPrimary }}>user #{l.user_id}</span>
                <span style={{ color: palette.textSecondary, flex: 1, margin: "0 12px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{l.question}</span>
                <span style={{ color: l.status === "ok" ? palette.teal : palette.danger }}>{l.status}</span>
              </div>
              <div style={{ display: "flex", gap: 12, marginTop: 3, fontSize: 10.5, color: palette.textSecondary, fontFamily: "'JetBrains Mono', monospace" }}>
                {l.model_used && <span>model: {l.model_used}</span>}
                <span>in: {l.input_tokens ?? 0} tok</span>
                <span>out: {l.output_tokens ?? 0} tok</span>
                <span>rows: {l.row_count ?? 0}</span>
              </div>
              {l.sql && <div style={{ marginTop: 3, fontSize: 10.5, color: palette.textSecondary, fontFamily: "'JetBrains Mono', monospace", whiteSpace: "pre-wrap" }}>{l.sql}</div>}
              {l.error_message && <div style={{ marginTop: 3, fontSize: 10.5, color: palette.danger }}>{l.error_message}</div>}
              {isSuperAdminUser(currentUser) && l.query_log_id != null && (
                <div style={{ marginTop: 5 }}>
                  <button
                    onClick={() => toggleAuditExpand(l.query_log_id)}
                    style={{ fontSize: 10.5, color: palette.amber, background: "none", border: "none", cursor: "pointer", padding: 0 }}
                  >
                    {expandedAudit[l.query_log_id] ? "▾ Hide" : "▸ Show"} LLM calls ({l.llm_call_count ?? 0})
                  </button>
                  {expandedAudit[l.query_log_id] && (
                    <div style={{ marginTop: 5, paddingLeft: 8, borderLeft: `2px solid ${palette.border}` }}>
                      {(llmCallsById[l.query_log_id] || []).length === 0 && (
                        <div style={{ fontSize: 10.5, color: palette.textSecondary }}>No LLM calls captured.</div>
                      )}
                      {(llmCallsById[l.query_log_id] || []).map((c, ci) => (
                        <div key={ci} style={{ marginBottom: 8, fontSize: 10.5, color: palette.textSecondary, fontFamily: "'JetBrains Mono', monospace" }}>
                          <div style={{ color: palette.textPrimary }}>
                            {c.call_type} · {c.model || "?"} · in {c.input_tokens ?? 0} / out {c.output_tokens ?? 0} tok · {c.latency_ms ?? 0} ms
                          </div>
                          {c.prompt_text && (
                            <div style={{ marginTop: 2, whiteSpace: "pre-wrap", maxHeight: 160, overflow: "auto" }}>
                              <span style={{ color: palette.amber }}>prompt:</span> {c.prompt_text}
                            </div>
                          )}
                          {c.response_text && (
                            <div style={{ marginTop: 2, whiteSpace: "pre-wrap", maxHeight: 160, overflow: "auto" }}>
                              <span style={{ color: palette.teal }}>response:</span> {c.response_text}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}
        </SectionCard>
      </div>
      {deleteConnTarget && (
        <div style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.55)", zIndex: 60, display: "flex", alignItems: "center", justifyContent: "center" }}>
          <div data-testid="delete-connection-confirm" style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 10, padding: 20, width: "min(420px, 90vw)", boxShadow: "0 10px 40px rgba(0,0,0,0.5)" }}>
            <div style={{ fontSize: 14, fontWeight: 600, color: palette.danger, marginBottom: 8 }}>Delete this database connection?</div>
            <div style={{ fontSize: 12, color: palette.textSecondary, marginBottom: 12 }}>
              This removes the connection and everything tied to it (access rules, glossary, chat history, saved metrics). This cannot be undone.
              To confirm, type the connection's name — <strong style={{ color: palette.textPrimary, fontFamily: "'JetBrains Mono', monospace" }}>{deleteConnTarget.name}</strong> — below.
            </div>
            <input
              data-testid="delete-connection-input"
              autoFocus
              value={deleteConnInput}
              onChange={(e) => setDeleteConnInput(e.target.value)}
              placeholder={deleteConnTarget.name}
              style={{ width: "100%", boxSizing: "border-box", background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 9px", color: palette.textPrimary, fontSize: 12.5, marginBottom: 10, fontFamily: "'JetBrains Mono', monospace" }}
            />
            {deleteConnError && <div style={{ fontSize: 11.5, color: palette.danger, marginBottom: 10 }}>{deleteConnError}</div>}
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                onClick={() => { setDeleteConnTarget(null); setDeleteConnInput(""); setDeleteConnError(""); }}
                style={{ background: "transparent", border: `1px solid ${palette.border}`, borderRadius: 6, padding: "7px 14px", color: palette.textSecondary, fontSize: 12, cursor: "pointer" }}
              >
                Cancel
              </button>
              <button
                data-testid="delete-connection-confirm-button"
                onClick={confirmDeleteConnection}
                disabled={deleteConnInput !== deleteConnTarget.name || deleteConnBusy}
                style={{
                  background: deleteConnInput === deleteConnTarget.name ? palette.danger : palette.surfaceAlt,
                  border: "none", borderRadius: 6, padding: "7px 14px", color: deleteConnInput === deleteConnTarget.name ? "#fff" : palette.textSecondary,
                  fontSize: 12, fontWeight: 600,
                  cursor: deleteConnInput === deleteConnTarget.name && !deleteConnBusy ? "pointer" : "not-allowed",
                  opacity: deleteConnBusy ? 0.6 : 1,
                }}
              >
                {deleteConnBusy ? "Deleting…" : "Delete permanently"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function DashboardsView({ isMobile }) {
  const [dashboards, setDashboards] = useState([]);
  const [openId, setOpenId] = useState(null);
  const [newName, setNewName] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  async function refresh() {
    setLoading(true);
    try {
      setDashboards(await api.listDashboards());
      setError("");
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { refresh(); }, []);

  async function create() {
    if (!newName.trim()) return;
    try {
      await api.createDashboard(newName.trim());
      setNewName("");
      await refresh();
    } catch (e) {
      setError(e.message);
    }
  }

  async function remove(id) {
    try {
      await api.deleteDashboard(id);
      if (openId === id) setOpenId(null);
      await refresh();
    } catch (e) {
      setError(e.message);
    }
  }

  if (openId != null) {
    return <DashboardDetail dashboardId={openId} onBack={() => { setOpenId(null); refresh(); }} isMobile={isMobile} />;
  }

  return (
    <div style={{ flex: 1, overflowY: "auto", padding: isMobile ? "16px 14px" : "20px 24px" }}>
      <div style={{ maxWidth: 1000, margin: "0 auto" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 15, color: palette.textPrimary, fontWeight: 600, marginBottom: 16 }}>
          <LayoutDashboard size={18} color={palette.amber} /> Dashboards
        </div>
        <div style={{ display: "flex", gap: 8, marginBottom: 18 }}>
          <input
            data-testid="new-dashboard-name"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && create()}
            placeholder="New dashboard name"
            style={{ flex: 1, maxWidth: 320, background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 8, padding: "8px 12px", color: palette.textPrimary, fontSize: 13, outline: "none" }}
          />
          <button data-testid="create-dashboard-button" onClick={create} style={{ display: "inline-flex", alignItems: "center", gap: 6, background: palette.amber, border: "none", borderRadius: 8, padding: "8px 14px", color: palette.bg, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}>
            <Plus size={14} /> Create
          </button>
        </div>
        {error && <div style={{ color: palette.danger, fontSize: 12.5, marginBottom: 12 }}>{error}</div>}
        {loading ? (
          <div style={{ color: palette.textSecondary, fontSize: 13 }}>Loading…</div>
        ) : dashboards.length === 0 ? (
          <div style={{ color: palette.textSecondary, fontSize: 13 }}>No dashboards yet. Create one above, then use “Save to dashboard” on any query result.</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(240px, 1fr))", gap: 12 }}>
            {dashboards.map((d) => (
              <div key={d.id} data-testid="dashboard-card" style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 10, padding: 14 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
                  <div onClick={() => setOpenId(d.id)} style={{ cursor: "pointer", flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: 13.5, color: palette.textPrimary, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{d.name}</div>
                    <div style={{ fontSize: 11, color: palette.textSecondary, marginTop: 4 }}>{d.tile_count} tile{d.tile_count === 1 ? "" : "s"}</div>
                  </div>
                  <button data-testid="delete-dashboard-button" onClick={() => remove(d.id)} title="Delete dashboard" style={{ background: "transparent", border: "none", padding: 2, cursor: "pointer", flexShrink: 0 }}>
                    <Trash2 size={14} color={palette.textSecondary} />
                  </button>
                </div>
                <button onClick={() => setOpenId(d.id)} style={{ marginTop: 12, background: "transparent", border: `1px solid ${palette.border}`, borderRadius: 6, padding: "5px 10px", color: palette.amber, fontSize: 11.5, cursor: "pointer" }}>Open</button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function DashboardDetail({ dashboardId, onBack, isMobile }) {
  const [dashboard, setDashboard] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  async function refresh() {
    setLoading(true);
    try {
      setDashboard(await api.getDashboard(dashboardId));
      setError("");
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { refresh(); }, [dashboardId]);

  async function removeTile(tileId) {
    try {
      await api.deleteTile(dashboardId, tileId);
      tileDataCache.delete(tileId);
      await refresh();
    } catch (e) {
      setError(e.message);
    }
  }

  return (
    <div style={{ flex: 1, overflowY: "auto", padding: isMobile ? "16px 14px" : "20px 24px" }}>
      <div style={{ maxWidth: 1200, margin: "0 auto" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 16 }}>
          <button onClick={onBack} style={{ display: "inline-flex", alignItems: "center", gap: 5, background: "transparent", border: `1px solid ${palette.border}`, borderRadius: 6, padding: "5px 10px", color: palette.textSecondary, fontSize: 12, cursor: "pointer" }}>
            <ChevronRight size={13} style={{ transform: "rotate(180deg)" }} /> Back
          </button>
          <div style={{ fontSize: 15, color: palette.textPrimary, fontWeight: 600 }}>{dashboard?.name || "Dashboard"}</div>
        </div>
        {error && <div style={{ color: palette.danger, fontSize: 12.5, marginBottom: 12 }}>{error}</div>}
        {loading ? (
          <div style={{ color: palette.textSecondary, fontSize: 13 }}>Loading…</div>
        ) : dashboard && dashboard.tiles.length === 0 ? (
          <div style={{ color: palette.textSecondary, fontSize: 13 }}>No tiles yet. Use “Save to dashboard” on a query result in Chat.</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(320px, 1fr))", gap: 16 }}>
            {dashboard && dashboard.tiles.map((t) => (
              <DashboardTileCard
                key={t.id}
                dashboardId={dashboardId}
                tile={t}
                onRemove={() => removeTile(t.id)}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

// In-memory only (module-level, not localStorage/backend) — survives a tile
// card unmounting when you navigate away from Boards and back (the view
// switch above unmounts DashboardsView entirely), so a tile you already
// clicked Refresh on doesn't ask you to click it again just for having left
// the page. Cleared only by an actual browser page reload, and explicitly on
// tile removal below — never treated as authoritative data at rest.
const tileDataCache = new Map();

function DashboardTileCard({ dashboardId, tile, onRemove }) {
  // Dashboards store no result data at rest — the parent's tile object always
  // has empty columns/rows for a refreshable tile. This component fetches its
  // OWN live data (only on an explicit Refresh/edit-question click, never
  // automatically on open — a board with many tiles would otherwise fire that
  // many live queries against the customer's database just from being viewed)
  // and holds it locally, applying the API response DIRECTLY rather than
  // triggering a parent board reload — a reload would just show the
  // (always-empty) stored snapshot again and wipe out the data just fetched.
  const cached = tileDataCache.get(tile.id);
  const [data, setData] = useState(cached || { columns: tile.columns, rows: tile.rows, visualization: tile.visualization, question: tile.question });
  const [busy, setBusy] = useState(false);
  const [loadedOnce, setLoadedOnce] = useState(!!cached);
  const [tileError, setTileError] = useState("");
  const [editing, setEditing] = useState(false);
  const [questionDraft, setQuestionDraft] = useState(tile.question || "");

  async function doRefresh() {
    setBusy(true);
    setTileError("");
    try {
      const fresh = await api.refreshTile(dashboardId, tile.id);
      const next = { columns: fresh.columns, rows: fresh.rows, visualization: fresh.visualization, question: fresh.question };
      setData(next);
      tileDataCache.set(tile.id, next);
    } catch (e) {
      // Nothing is persisted, so there's no stale snapshot to fall back to —
      // just surface the error; whatever was last successfully loaded stays shown.
      setTileError(e.message);
    } finally {
      setBusy(false);
      setLoadedOnce(true);
    }
  }

  async function saveQuestion() {
    if (!questionDraft.trim()) {
      setTileError("Question cannot be empty.");
      return;
    }
    setBusy(true);
    setTileError("");
    try {
      const fresh = await api.updateTileQuestion(dashboardId, tile.id, questionDraft.trim());
      const next = { columns: fresh.columns, rows: fresh.rows, visualization: fresh.visualization, question: fresh.question };
      setData(next);
      tileDataCache.set(tile.id, next);
      setEditing(false);
    } catch (e) {
      setTileError(e.message);
    } finally {
      setBusy(false);
      setLoadedOnce(true);
    }
  }

  const iconBtn = { background: "transparent", border: "none", padding: 2, cursor: "pointer", flexShrink: 0 };

  return (
    <div data-testid="dashboard-tile" style={{ background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 10, padding: 14 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8, marginBottom: 6 }}>
        <div style={{ fontSize: 13, color: palette.textPrimary, fontWeight: 600, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis" }}>{tile.title}</div>
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
          {tile.refreshable && (
            <button data-testid="tile-refresh-button" onClick={doRefresh} disabled={busy} title="Refresh data" style={iconBtn}>
              {busy ? <Loader2 size={13} color={palette.textSecondary} className="spin" /> : <RefreshCw size={13} color={palette.textSecondary} />}
            </button>
          )}
          {tile.refreshable && (
            <button data-testid="tile-edit-question" onClick={() => { setEditing((v) => !v); setQuestionDraft(data.question || ""); }} disabled={busy} title="Edit question" style={iconBtn}>
              <Pencil size={13} color={palette.textSecondary} />
            </button>
          )}
          <button data-testid="tile-csv-button" onClick={() => downloadResultAsCsv(data.columns, data.rows)} title="Download CSV" style={iconBtn}>
            <Download size={13} color={palette.textSecondary} />
          </button>
          <button data-testid="delete-tile-button" onClick={onRemove} title="Remove tile" style={iconBtn}>
            <Trash2 size={13} color={palette.textSecondary} />
          </button>
        </div>
      </div>
      {editing && (
        <div style={{ display: "flex", gap: 6, marginBottom: 8 }}>
          <input
            value={questionDraft}
            onChange={(e) => setQuestionDraft(e.target.value)}
            placeholder="New question"
            style={{ flex: 1, minWidth: 0, background: palette.surfaceAlt, border: `1px solid ${palette.border}`, borderRadius: 6, padding: "6px 8px", color: palette.textPrimary, fontSize: 12 }}
          />
          <button onClick={saveQuestion} disabled={busy} style={{ background: palette.amber, border: "none", borderRadius: 6, padding: "5px 10px", color: palette.bg, fontSize: 11.5, fontWeight: 600, cursor: "pointer" }}>{busy ? "…" : "Update"}</button>
        </div>
      )}
      {tileError && <div style={{ fontSize: 10.5, color: palette.danger, marginBottom: 8 }}>{tileError}</div>}
      {tile.refreshable && busy && !loadedOnce ? (
        <div style={{ color: palette.textSecondary, fontSize: 12, padding: "8px 0" }}>Loading…</div>
      ) : tile.refreshable && !loadedOnce ? (
        <div style={{ color: palette.textSecondary, fontSize: 12, padding: "8px 0", textAlign: "center" }}>
          Click <RefreshCw size={11} style={{ verticalAlign: "middle" }} /> Refresh above to load this tile's data.
        </div>
      ) : (
        <ResultTable columns={data.columns} rows={data.rows} visualization={data.visualization} />
      )}
      <div style={{ fontSize: 10, color: palette.textSecondary, marginTop: 8 }}>saved {new Date(tile.created_at).toLocaleDateString()}</div>
    </div>
  );
}

const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

function ReportsView({ isMobile, connections }) {
  const [reports, setReports] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");

  const [connectionId, setConnectionId] = useState("");
  const [title, setTitle] = useState("");
  const [question, setQuestion] = useState("");
  const [frequency, setFrequency] = useState("daily");
  const [hour, setHour] = useState(8);
  const [minute, setMinute] = useState(0);
  const [dayOfWeek, setDayOfWeek] = useState(0);
  const [channel, setChannel] = useState("email");
  const [recipientEmail, setRecipientEmail] = useState("");
  const [recipientWhatsapp, setRecipientWhatsapp] = useState("");
  const [saving, setSaving] = useState(false);

  async function refresh() {
    setLoading(true);
    try {
      setReports(await api.listScheduledReports());
      setError("");
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { refresh(); }, []);
  useEffect(() => {
    if (!connectionId && connections && connections.length > 0) setConnectionId(String(connections[0].id));
  }, [connections]);

  async function create() {
    if (!connectionId || !title.trim() || !question.trim()) {
      setError("Connection, title and question are required.");
      return;
    }
    setSaving(true);
    try {
      const body = {
        connection_id: Number(connectionId),
        title: title.trim(),
        question: question.trim(),
        frequency,
        hour: Number(hour),
        minute: Number(minute),
        channel,
      };
      if (frequency === "weekly") body.day_of_week = Number(dayOfWeek);
      if (channel === "email" || channel === "both") body.recipient_email = recipientEmail.trim() || null;
      if (channel === "whatsapp" || channel === "both") body.recipient_whatsapp = recipientWhatsapp.trim() || null;
      await api.createScheduledReport(body);
      setTitle(""); setQuestion(""); setRecipientEmail(""); setRecipientWhatsapp("");
      setError(""); setNote("Scheduled report created.");
      await refresh();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  }

  async function togglePause(r) {
    try {
      await api.updateScheduledReport(r.id, { is_active: !r.is_active });
      await refresh();
    } catch (e) { setError(e.message); }
  }

  async function remove(id) {
    try {
      await api.deleteScheduledReport(id);
      await refresh();
    } catch (e) { setError(e.message); }
  }

  async function runNow(id) {
    setNote("");
    try {
      const res = await api.runScheduledReportNow(id);
      setNote(`Run triggered — status: ${res.status}`);
      await refresh();
    } catch (e) { setError(e.message); }
  }

  const inputStyle = { background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 8, padding: "8px 10px", color: palette.textPrimary, fontSize: 13, outline: "none" };
  const labelStyle = { fontSize: 11, color: palette.textSecondary, marginBottom: 4, display: "block" };

  return (
    <div style={{ flex: 1, overflowY: "auto", padding: isMobile ? "16px 14px" : "20px 24px" }}>
      <div style={{ maxWidth: 1000, margin: "0 auto" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 15, color: palette.textPrimary, fontWeight: 600, marginBottom: 16 }}>
          <Clock size={18} color={palette.amber} /> Scheduled reports
        </div>

        <SectionCard title="New scheduled report" icon={<Plus size={14} color={palette.amber} />}>
          <div style={{ display: "grid", gridTemplateColumns: isMobile ? "1fr" : "1fr 1fr", gap: 12 }}>
            <div>
              <label style={labelStyle}>Connection</label>
              <select data-testid="report-connection" value={connectionId} onChange={(e) => setConnectionId(e.target.value)} style={{ ...inputStyle, width: "100%", boxSizing: "border-box" }}>
                <option value="">Select a connection…</option>
                {(connections || []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </div>
            <div>
              <label style={labelStyle}>Title</label>
              <input data-testid="report-title" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Monthly sales" style={{ ...inputStyle, width: "100%", boxSizing: "border-box" }} />
            </div>
          </div>
          <div style={{ marginTop: 12 }}>
            <label style={labelStyle}>Question</label>
            <input data-testid="report-question" value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="total sales this month by region" style={{ ...inputStyle, width: "100%", boxSizing: "border-box" }} />
          </div>
          <div style={{ display: "grid", gridTemplateColumns: isMobile ? "1fr 1fr" : "repeat(4, 1fr)", gap: 12, marginTop: 12 }}>
            <div>
              <label style={labelStyle}>Frequency</label>
              <select data-testid="report-frequency" value={frequency} onChange={(e) => setFrequency(e.target.value)} style={{ ...inputStyle, width: "100%", boxSizing: "border-box" }}>
                <option value="daily">Daily</option>
                <option value="weekly">Weekly</option>
              </select>
            </div>
            {frequency === "weekly" && (
              <div>
                <label style={labelStyle}>Day</label>
                <select data-testid="report-day" value={dayOfWeek} onChange={(e) => setDayOfWeek(e.target.value)} style={{ ...inputStyle, width: "100%", boxSizing: "border-box" }}>
                  {WEEKDAYS.map((d, i) => <option key={i} value={i}>{d}</option>)}
                </select>
              </div>
            )}
            <div>
              <label style={labelStyle}>Hour (UTC)</label>
              <input data-testid="report-hour" type="number" min={0} max={23} value={hour} onChange={(e) => setHour(e.target.value)} style={{ ...inputStyle, width: "100%", boxSizing: "border-box" }} />
            </div>
            <div>
              <label style={labelStyle}>Minute</label>
              <input data-testid="report-minute" type="number" min={0} max={59} value={minute} onChange={(e) => setMinute(e.target.value)} style={{ ...inputStyle, width: "100%", boxSizing: "border-box" }} />
            </div>
          </div>
          <div style={{ display: "grid", gridTemplateColumns: isMobile ? "1fr" : "1fr 1fr", gap: 12, marginTop: 12 }}>
            <div>
              <label style={labelStyle}>Channel</label>
              <select data-testid="report-channel" value={channel} onChange={(e) => setChannel(e.target.value)} style={{ ...inputStyle, width: "100%", boxSizing: "border-box" }}>
                <option value="email">Email</option>
                <option value="whatsapp">WhatsApp</option>
                <option value="both">Both</option>
              </select>
            </div>
            {(channel === "email" || channel === "both") && (
              <div>
                <label style={labelStyle}>Recipient email (blank = your login email)</label>
                <input data-testid="report-recipient-email" value={recipientEmail} onChange={(e) => setRecipientEmail(e.target.value)} placeholder="you@company.com" style={{ ...inputStyle, width: "100%", boxSizing: "border-box" }} />
              </div>
            )}
            {(channel === "whatsapp" || channel === "both") && (
              <div>
                <label style={labelStyle}>Recipient WhatsApp (E.164)</label>
                <input data-testid="report-recipient-whatsapp" value={recipientWhatsapp} onChange={(e) => setRecipientWhatsapp(e.target.value)} placeholder="+15551230000" style={{ ...inputStyle, width: "100%", boxSizing: "border-box" }} />
              </div>
            )}
          </div>
          {error && <div style={{ color: palette.danger, fontSize: 12.5, marginTop: 12 }}>{error}</div>}
          {note && <div style={{ color: palette.teal, fontSize: 12.5, marginTop: 12 }}>{note}</div>}
          <div style={{ marginTop: 14 }}>
            <button data-testid="create-report-button" disabled={saving} onClick={create} style={{ display: "inline-flex", alignItems: "center", gap: 6, background: palette.amber, border: "none", borderRadius: 8, padding: "8px 14px", color: palette.bg, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}>
              <Plus size={14} /> {saving ? "Creating…" : "Create schedule"}
            </button>
          </div>
        </SectionCard>

        <SectionCard title="Your scheduled reports" icon={<Clock size={14} color={palette.amber} />}>
          {loading ? (
            <div style={{ color: palette.textSecondary, fontSize: 13 }}>Loading…</div>
          ) : reports.length === 0 ? (
            <div style={{ color: palette.textSecondary, fontSize: 13 }}>No scheduled reports yet.</div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {reports.map((r) => (
                <div key={r.id} data-testid="report-row" style={{ border: `1px solid ${palette.border}`, borderRadius: 8, padding: 12, display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12 }}>
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontSize: 13.5, color: palette.textPrimary, fontWeight: 600 }}>{r.title}</div>
                    <div style={{ fontSize: 11.5, color: palette.textSecondary, marginTop: 3, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r.question}</div>
                    <div style={{ fontSize: 11, color: palette.textSecondary, marginTop: 5 }}>
                      {r.frequency === "weekly" ? `Weekly (${WEEKDAYS[r.day_of_week] || "?"})` : "Daily"} at {String(r.hour).padStart(2, "0")}:{String(r.minute).padStart(2, "0")} UTC · {r.channel} · {r.is_active ? "active" : "paused"}
                      {r.last_status ? ` · last: ${r.last_status}` : ""}
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
                    <button data-testid="report-run-now" onClick={() => runNow(r.id)} title="Run now" style={{ background: "transparent", border: `1px solid ${palette.border}`, borderRadius: 6, padding: "5px 8px", color: palette.amber, fontSize: 11, cursor: "pointer" }}>Run now</button>
                    <button data-testid="report-pause" onClick={() => togglePause(r)} title={r.is_active ? "Pause" : "Resume"} style={{ background: "transparent", border: `1px solid ${palette.border}`, borderRadius: 6, padding: "5px 8px", color: palette.textSecondary, fontSize: 11, cursor: "pointer" }}>{r.is_active ? "Pause" : "Resume"}</button>
                    <button data-testid="report-delete" onClick={() => remove(r.id)} title="Delete" style={{ background: "transparent", border: "none", padding: 4, cursor: "pointer" }}><Trash2 size={14} color={palette.textSecondary} /></button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </SectionCard>
      </div>
    </div>
  );
}

export default function App() {
  const [user, setUser] = useState(getStoredUser());
  const [model, setModel] = useState(models[0]);
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState([]);
  const [view, setView] = useState("chat");
  const [connections, setConnections] = useState([]);
  const [activeConnectionId, setActiveConnectionId] = useState(null);
  const [schema, setSchema] = useState(null);
  const [sessionId, setSessionId] = useState(null);
  const [sessions, setSessions] = useState([]);
  const [sending, setSending] = useState(false);
  const [loadError, setLoadError] = useState(null);
  const [sessionNotice, setSessionNotice] = useState(null);
  const [voiceEnabled, setVoiceEnabled] = useState(false);

  // Admin-controlled global toggle for the mic / speech-to-text button.
  useEffect(() => {
    api.getAuthConfig().then((c) => setVoiceEnabled(!!c.voice_input_enabled)).catch(() => {});
  }, [user]);

  const refreshConnections = async (organizationId) => {
    try {
      const list = await api.listConnections(organizationId);
      setConnections(list);
      if (!activeConnectionId && list.length > 0) setActiveConnectionId(list[0].id);
      setLoadError(null);
    } catch (e) {
      setLoadError("Can't reach the backend at localhost:8000 — is `uvicorn app.main:app --reload` running?");
    }
  };

  const loadSessions = async (connectionId) => {
    const list = await api.listSessions(connectionId);
    setSessions(list);
    return list;
  };

  const newChat = async () => {
    if (!activeConnectionId) return;
    const s = await api.createSession(activeConnectionId);
    setSessionId(s.id);
    setMessages([]);
    loadSessions(activeConnectionId);
  };

  const selectSession = async (id) => {
    setSessionId(id);
    const history = await api.getHistory(id);
    setMessages(
      history.map((h) => ({
        role: "user",
        text: h.question,
        _historical: true,
      })).flatMap((m, i) => [
        m,
        { role: "assistant", text: history[i].status === "ok" ? `${history[i].row_count} row(s) returned.` : history[i].status, sql: history[i].sql },
      ])
    );
  };

  const deleteSession = async (id) => {
    await api.deleteSession(id);
    const remaining = sessions.filter((s) => s.id !== id);
    setSessions(remaining);
    if (id !== sessionId) return;
    setMessages([]);
    if (remaining.length > 0) {
      selectSession(remaining[0].id);
    } else {
      setSessionId(null);
      newChat();
    }
  };

  useEffect(() => { if (user) refreshConnections(); }, [user]);

  useEffect(() => {
    if (!activeConnectionId) return;
    if (isOrgAdminUser(user)) {
      api.getSchema(activeConnectionId).then(setSchema).catch(() => setSchema(null));
    }
    loadSessions(activeConnectionId).then((list) => {
      if (list.length > 0) selectSession(list[0].id);
      else newChat();
    });
  }, [activeConnectionId]);

  const activeConnection = connections.find((c) => c.id === activeConnectionId);

  const logout = (reason) => {
    setToken(null);
    setStoredUser(null);
    setUser(null);
    setConnections([]);
    setActiveConnectionId(null);
    setMessages([]);
    setSessionNotice(reason || null);
  };

  // api.js dispatches this the moment any request comes back 401 (expired/invalid
  // token) — without this, a stale `user` object in state would keep the chat UI
  // rendered even though the backend has already stopped honoring the session.
  useEffect(() => {
    const onExpired = () => logout("Your session expired — please log in again.");
    window.addEventListener("auth:expired", onExpired);
    return () => window.removeEventListener("auth:expired", onExpired);
  }, []);

  // The IdP -> /auth/sso/callback -> here round trip lands the browser back
  // with ?sso_code=... in the URL (see backend/app/sso_code_store.py for why
  // it's a one-time code, never the real JWT, in that URL). Exchange it for
  // an actual session immediately, then strip it from the URL so a refresh
  // or a copy-pasted link doesn't try to reuse an already-consumed code.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const code = params.get("sso_code");
    if (!code) return;
    window.history.replaceState({}, "", window.location.pathname);
    api.exchangeSsoCode(code)
      .then((res) => {
        setToken(res.token);
        setStoredUser(res.user);
        setSessionNotice(null);
        setUser(res.user);
      })
      .catch((e) => setSessionNotice(e.message || "SSO login failed — please try again."));
  }, []);

  const send = async () => {
    if (!input.trim() || !activeConnectionId || !sessionId || sending) return;
    const question = input.trim();
    setMessages((m) => [...m, { role: "user", text: question }]);
    setInput("");
    setSending(true);

    try {
      const res = await api.sendQuery({
        connection_id: activeConnectionId,
        session_id: sessionId,
        question,
        model: model.providerKey,
      });

      if (res.needs_clarification) {
        setMessages((m) => [...m, { role: "guard", text: res.clarification_question }]);
      } else {
        setMessages((m) => [...m, {
          role: "assistant",
          question,
          text: res.summary || summarizeResultClientSide(res.columns, res.rows),
          sql: res.sql,
          columns: res.columns,
          rows: res.rows,
          fromCache: res.from_cache,
          queryLogId: res.query_log_id,
          visualization: res.visualization,
        }]);
      }
    } catch (e) {
      setMessages((m) => [...m, { role: "error", text: e.message }]);
    } finally {
      setSending(false);
      loadSessions(activeConnectionId);
    }
  };

  const isMobile = useIsMobile();
  const [drawerOpen, setDrawerOpen] = useState(false);
  // Auto-close the mobile drawer when leaving the chat view, switching chats, or
  // growing back to a desktop viewport.
  useEffect(() => { setDrawerOpen(false); }, [view, sessionId, isMobile]);

  if (!user) {
    return <LoginScreen onAuthed={(u) => { setSessionNotice(null); setUser(u); }} notice={sessionNotice} />;
  }

  const showSidebar = view === "chat" && (!isMobile || drawerOpen);

  return (
    <div style={{ display: "flex", height: "100dvh", background: palette.bg, fontFamily: "Inter, system-ui, sans-serif" }}>
      <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet" />
      <style>{`
        @media (max-width: 768px) {
          .qf-form-grid { grid-template-columns: 1fr !important; }
          .qf-admin-pad { padding: 16px 14px !important; }
        }
      `}</style>
      <NavRail view={view} setView={setView} isAdmin={isOrgAdminUser(user)} />
      {isMobile && drawerOpen && view === "chat" && (
        <div onClick={() => setDrawerOpen(false)} style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.5)", zIndex: 39 }} />
      )}
      {showSidebar && <Sidebar schema={schema} connectionName={activeConnection?.name} sessions={sessions} activeSessionId={sessionId} onSelectSession={selectSession} onNewChat={newChat} onDeleteSession={deleteSession} isAdmin={isOrgAdminUser(user)} isMobile={isMobile} onClose={() => setDrawerOpen(false)} />}
      <div style={{ flex: 1, display: "flex", flexDirection: "column", minWidth: 0 }}>
        <TopBar model={model} setModel={setModel} connections={connections} activeConnectionId={activeConnectionId} setActiveConnectionId={setActiveConnectionId} user={user} onLogout={logout} showMenuButton={isMobile && view === "chat"} onMenuClick={() => setDrawerOpen(true)} isMobile={isMobile} />

        {loadError && (
          <div style={{ margin: 16, padding: 12, border: `1px solid ${palette.danger}66`, background: "#D96C6C14", color: palette.danger, borderRadius: 8, fontSize: 12.5 }}>
            {loadError}
          </div>
        )}

        {view === "chat" ? (
          <>
            <div data-testid="messages-container" style={{ flex: 1, overflowY: "auto", padding: isMobile ? "16px 14px" : "20px 24px" }}>
              <div style={{ maxWidth: 720, margin: "0 auto" }}>
                {messages.length === 0 && !loadError && (
                  <div style={{ color: palette.textSecondary, fontSize: 13, textAlign: "center", marginTop: 60 }}>
                    {activeConnectionId ? "Ask your database a question below." : isOrgAdminUser(user) ? "First add a connection in the Admin tab." : "No database is connected yet — contact your admin."}
                  </div>
                )}
                {messages.map((m, i) => <ChatMessage key={i} msg={m} showSql={isOrgAdminUser(user)} />)}
                {sending && (
                  <div data-testid="sending-indicator" style={{ display: "flex", alignItems: "center", gap: 8, color: palette.textSecondary, fontSize: 12.5 }}>
                    <Loader2 size={13} /> generating SQL...
                  </div>
                )}
              </div>
            </div>

            <div style={{ padding: isMobile ? "12px 14px 16px" : "14px 24px 20px", borderTop: `1px solid ${palette.border}` }}>
              <div style={{ maxWidth: 720, margin: "0 auto", position: "relative" }}>
                <input
                  data-testid="chat-input"
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && send()}
                  placeholder="Ask your database a question..."
                  disabled={!activeConnectionId || !sessionId}
                  style={{ width: "100%", background: palette.surface, border: `1px solid ${palette.border}`, borderRadius: 10, padding: voiceEnabled ? "12px 68px 12px 14px" : "12px 44px 12px 14px", color: palette.textPrimary, fontSize: 13.5, outline: "none", boxSizing: "border-box" }}
                />
                {voiceEnabled && (
                  <VoiceButton
                    disabled={!activeConnectionId || !sessionId}
                    onTranscript={(text) => setInput((prev) => (prev ? prev.trim() + " " : "") + text)}
                  />
                )}
                <Send data-testid="send-button" size={16} color={palette.amber} style={{ position: "absolute", right: 14, top: 12, cursor: "pointer" }} onClick={send} />
              </div>
              <div style={{ maxWidth: 720, margin: "6px auto 0", fontSize: 10.5, color: palette.textSecondary, display: "flex", alignItems: "center", gap: 5 }}>
                <Lock size={10} /> Row-level rules active — restricted columns hidden per user
              </div>
            </div>
          </>
        ) : view === "dashboards" ? (
          <DashboardsView isMobile={isMobile} />
        ) : view === "reports" ? (
          <ReportsView isMobile={isMobile} connections={connections} />
        ) : isOrgAdminUser(user) ? (
          <AdminView connections={connections} refreshConnections={refreshConnections} activeConnectionId={activeConnectionId} activeSchema={schema} voiceEnabled={voiceEnabled} setVoiceEnabled={setVoiceEnabled} currentUser={user} />
        ) : (
          <div style={{ padding: 24, color: palette.textSecondary, fontSize: 13 }}>This section is not available for your account.</div>
        )}
      </div>
    </div>
  );
}
