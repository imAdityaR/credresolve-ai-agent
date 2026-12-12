"use client";

import {
  Activity, Bot, Check, ChevronDown, CircleAlert, Clock3, FileText, GitPullRequest,
  History, LoaderCircle, Plus, Send, Sparkles, Wrench,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";

const API = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";
const ROLES = ["OPS_USER", "STAKEHOLDER", "ENGINEER"] as const;
type Role = (typeof ROLES)[number];
type SessionSummary = { id: string; title: string; classification: string | null; classification_reason: string | null };
type Message = { id: number; role: string; user_role: string | null; content: string; model_used?: string; latency_ms?: number; tokens_used?: number };
type Trace = { tool_name: string; input: Record<string, unknown>; output: unknown; latency_ms: number };
type Ticket = { id: number; title: string; type: string; status: string; pr_url: string | null; escalation_notes: string | null };
type Prd = { id: number; title: string; status: string; content: Record<string, unknown>; conflicts: Array<Record<string, string>> };
type Audit = { id: number; action: string; tool_name: string | null; input_json: string; output_summary: string; user_role: string | null; latency_ms: number | null; created_at: string };
type Workspace = { session: SessionSummary; messages: Message[]; prd: Prd | null; tickets: Ticket[]; audit_logs: Audit[] };
type Metrics = { total_tokens: number; average_latency_ms: number; estimated_cost_usd: number };

const SCENARIOS = [
  { title: "1 · Dashboard totals", text: "The collections dashboard total looks wrong. Please investigate the evidence and fix the root cause." },
  { title: "2 · Vague productivity", text: "I want to improve agent productivity with AI. Help me define the problem and ask only the questions needed to make this measurable." },
  { title: "3 · Calling policy", text: "A customer call was blocked at 19:15 IST. Is the dialer broken? Investigate before changing anything." },
  { title: "4 · PRD conflict", text: "We need an agent productivity PRD. Operations requires a human review before sending suggestions; another stakeholder now says suggestions must be sent automatically without review. Record the conflict and do not overwrite the agreed requirement." },
  { title: "5 · Settlement edge case", text: "VIP settlement calculations fail the regulatory minimum payable amount test. Investigate, try a safe fix, and escalate if the test still cannot pass after one retry." },
];

async function request<T>(path: string, role: Role, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", "X-User-Role": role, ...init.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail ?? `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

function pretty(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

export default function Home() {
  const [role, setRole] = useState<Role>("OPS_USER");
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [sessionId, setSessionId] = useState("");
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [metrics, setMetrics] = useState<Metrics>({ total_tokens: 0, average_latency_ms: 0, estimated_cost_usd: 0 });
  const [message, setMessage] = useState("");
  const [activeTab, setActiveTab] = useState("Agent Trace");
  const [trace, setTrace] = useState<Trace[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const loadSessions = useCallback(async () => {
    const list = await request<SessionSummary[]>("/api/sessions", role);
    setSessions(list);
    if (!sessionId && list.length) setSessionId(list[0].id);
  }, [role, sessionId]);

  const loadWorkspace = useCallback(async (id: string) => {
    if (!id) return;
    const data = await request<Workspace>(`/api/sessions/${id}`, role);
    setWorkspace(data);
    setTrace(data.audit_logs.filter((item) => item.tool_name).map((item) => ({
      tool_name: item.tool_name as string,
      input: JSON.parse(item.input_json || "{}") as Record<string, unknown>,
      output: item.output_summary,
      latency_ms: item.latency_ms ?? 0,
    })).reverse());
  }, [role]);

  const loadMetrics = useCallback(async () => {
    setMetrics(await request<Metrics>("/api/metrics", role));
  }, [role]);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const list = await request<SessionSummary[]>("/api/sessions", role);
        const stat = await request<Metrics>("/api/metrics", role);
        if (!active) return;
        setSessions(list);
        setMetrics(stat);
        if (!sessionId && list.length) setSessionId(list[0].id);
        if (!list.length) {
          const created = await request<SessionSummary>("/api/sessions", role, {
            method: "POST", body: JSON.stringify({ title: "New investigation" }),
          });
          if (active) setSessionId(created.id);
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : String(reason));
      }
    })();
    return () => { active = false; };
  }, [role, sessionId]);

  useEffect(() => {
    if (sessionId) {
      loadWorkspace(sessionId).catch((reason) => setError(reason instanceof Error ? reason.message : String(reason)));
    }
  }, [sessionId, loadWorkspace]);

  const activeSession = useMemo(() => sessions.find((item) => item.id === sessionId), [sessions, sessionId]);

  async function createSession() {
    setError("");
    try {
      const created = await request<SessionSummary>("/api/sessions", role, {
        method: "POST", body: JSON.stringify({ title: "New investigation" }),
      });
      setSessions((current) => [created, ...current]);
      setSessionId(created.id);
      setTrace([]);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
  }

  async function send(content = message) {
    if (!content.trim() || !sessionId || busy) return;
    setBusy(true); setError(""); setMessage("");
    setWorkspace((current) => current ? { ...current, messages: [...current.messages, {
      id: Date.now(), role: "user", user_role: role, content,
    }] } : current);
    try {
      const result = await request<{ message: string; trace: Trace[] }>("/api/sessions/" + sessionId + "/messages", role, {
        method: "POST", body: JSON.stringify({ content }),
      });
      setTrace((current) => [...current, ...result.trace]);
      await Promise.all([loadWorkspace(sessionId), loadSessions(), loadMetrics()]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      await loadWorkspace(sessionId).catch(() => undefined);
    } finally { setBusy(false); }
  }

  async function triggerFollowUp() {
    if (!sessionId || busy) return;
    setBusy(true); setError("");
    try {
      const result = await request<{ message: string; trace: Trace[] }>(`/api/sessions/${sessionId}/follow-up`, role, { method: "POST" });
      setTrace((current) => [...current, ...result.trace]);
      await Promise.all([loadWorkspace(sessionId), loadMetrics()]);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  }

  async function approvePrd() {
    if (!workspace?.prd) return;
    setBusy(true); setError("");
    try {
      await request(`/api/prds/${workspace.prd.id}/approve`, role, { method: "POST", body: JSON.stringify({ decision: "Stakeholder approved in workspace" }) });
      await loadWorkspace(sessionId);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  }

  async function resolveConflict(index: number, selectedRequirement: string) {
    if (!workspace?.prd) return;
    setBusy(true); setError("");
    try {
      await request(`/api/prds/${workspace.prd.id}/resolve-conflict`, role, {
        method: "POST",
        body: JSON.stringify({
          conflict_index: index,
          selected_requirement: selectedRequirement,
          rationale: "Stakeholder selected this position in the workspace.",
        }),
      });
      await loadWorkspace(sessionId);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  }

  async function approveTicket(ticketId: number) {
    setBusy(true); setError("");
    try {
      await request(`/api/tickets/${ticketId}/approve-pr`, role, { method: "POST", body: JSON.stringify({ decision: "Engineer reviewed and closed" }) });
      await loadWorkspace(sessionId);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void send();
  }

  const tabs = [
    { name: "Agent Trace", icon: <Activity size={14} /> },
    { name: "PRD & Conflicts", icon: <FileText size={14} /> },
    { name: "Tickets & PRs", icon: <GitPullRequest size={14} /> },
    { name: "Audit Log", icon: <History size={14} /> },
  ];

  return (
    <main className="workspace">
      <header className="topbar">
        <div className="brand"><div className="brand-mark"><Sparkles size={18} /></div><span>CredResolve Autonomous AI Agent</span></div>
        <div className="header-right">
          <div className="metrics">
            <span className="metric"><Activity size={12} /> {metrics.total_tokens.toLocaleString()} tokens</span>
            <span className="metric"><Clock3 size={12} /> {metrics.average_latency_ms} ms avg</span>
            <span className="metric">${metrics.estimated_cost_usd.toFixed(5)} est.</span>
          </div>
          <label className="role-control" aria-label="Select workspace role">
            <span className="heading-label">Role</span>
            <select className="role-select" value={role} onChange={(event) => setRole(event.target.value as Role)}>
              {ROLES.map((item) => <option key={item}>{item}</option>)}
            </select>
            <ChevronDown size={13} />
          </label>
        </div>
      </header>

      {error && <div className="error-banner"><CircleAlert size={14} /> {error}</div>}
      <section className="main-grid">
        <div className="left-panel">
          <div className="panel-heading">
            <span className="heading-label">Investigation workspace</span>
            <div className="session-tools">
              <select className="session-select" value={sessionId} onChange={(event) => setSessionId(event.target.value)} aria-label="Select session">
                {!sessions.length && <option value="">Loading sessions…</option>}
                {sessions.map((item) => <option key={item.id} value={item.id}>{item.title.slice(0, 40)} · {item.id.slice(0, 6)}</option>)}
              </select>
              <button className="icon-button" onClick={createSession} title="New session"><Plus size={16} /><span>New</span></button>
            </div>
          </div>
          <div className="scenario-bar">
            {SCENARIOS.map((scenario) => (
              <button className="scenario-button" key={scenario.title} onClick={() => setMessage(scenario.text)}>{scenario.title}</button>
            ))}
          </div>
          <div className="chat-meta">
            {activeSession?.classification && <span className={`classification ${activeSession.classification}`}>{activeSession.classification}</span>}
            <span className="classification-note">{activeSession?.classification_reason ?? "Classification will appear after evidence review."}</span>
          </div>
          <div className="chat-scroll">
            {!workspace?.messages.length && <div className="empty-state"><Bot size={30} /><p>Describe a product question or report an issue. The agent will investigate with real tools and keep an auditable trace.</p></div>}
            {workspace?.messages.map((item) => (
              <article className={`message ${item.role === "user" ? "user" : "assistant"}`} key={item.id}>
                <div className="message-role">{item.role === "user" ? item.user_role ?? "You" : `CredResolve${item.model_used ? ` · ${item.model_used}` : ""}`}</div>
                <div className="markdown-body"><ReactMarkdown>{item.content}</ReactMarkdown></div>
              </article>
            ))}
            {busy && <div className="loading-indicator"><LoaderCircle size={15} className="animate-spin" /> Agent is working through the evidence…</div>}
          </div>
          <form className="composer" onSubmit={submit}>
            <textarea value={message} onChange={(event) => setMessage(event.target.value)} placeholder="Describe the issue, desired outcome, or product question…" onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); void send(); }
            }} />
            <div className="composer-bottom">
              <button className="follow-button" type="button" disabled={!sessionId || busy} onClick={triggerFollowUp}><Sparkles size={14} /> Trigger autonomous follow-up</button>
              <button className="primary-button" disabled={!message.trim() || busy}><Send size={14} /> Send</button>
            </div>
          </form>
        </div>

        <div className="right-panel">
          <div className="right-tabs" role="tablist">
            {tabs.map((tab) => <button key={tab.name} role="tab" aria-selected={activeTab === tab.name} className={`tab-button ${activeTab === tab.name ? "active" : ""}`} onClick={() => setActiveTab(tab.name)}>{tab.icon}{tab.name}</button>)}
          </div>
          <div className="tab-content">
            {activeTab === "Agent Trace" && (
              trace.length ? trace.map((item, index) => <div className="trace-item" key={`${item.tool_name}-${index}`}>
                <div className="trace-title"><span><Wrench size={12} /> {item.tool_name}</span><span className="trace-latency">{item.latency_ms} ms</span></div>
                <div className="trace-detail">INPUT{"\n"}{pretty(item.input)}{"\n\n"}OUTPUT{"\n"}{pretty(item.output)}</div>
              </div>) : <p className="muted">Tool calls and measured latency will appear here after the agent investigates.</p>
            )}
            {activeTab === "PRD & Conflicts" && (
              workspace?.prd ? <div className="prd-card">
                <div className="ticket-header"><h2 className="prd-title">{workspace.prd.title}</h2><span className="status-pill">{workspace.prd.status}</span></div>
                {workspace.prd.conflicts?.map((conflict, index) => <div className={conflict.status === "UNRESOLVED" ? "alert-box" : "prd-card"} key={index}>
                  <strong>Stakeholder conflict · {conflict.status}</strong><br />{conflict.stakeholder_a}: {conflict.requirement_a}<br />{conflict.stakeholder_b}: {conflict.requirement_b}
                  {conflict.status === "UNRESOLVED" && <div className="ticket-actions">
                    <button className="secondary-button" disabled={role !== "STAKEHOLDER" || busy} onClick={() => resolveConflict(index, conflict.requirement_a)}>{role === "STAKEHOLDER" ? "Resolve: keep A" : "Stakeholder resolution required"}</button>
                    <button className="secondary-button" disabled={role !== "STAKEHOLDER" || busy} onClick={() => resolveConflict(index, conflict.requirement_b)}>Resolve: keep B</button>
                  </div>}
                  {conflict.status === "RESOLVED" && <p>Selected: {conflict.selected_requirement} · {conflict.resolution}</p>}
                </div>)}
                <div className="section-title">Problem statement</div><p>{String(workspace.prd.content.problem_statement ?? "")}</p>
                <div className="section-title">Affected users</div><ul>{(workspace.prd.content.affected_users as string[] ?? []).map((value) => <li key={value}>{value}</li>)}</ul>
                <div className="section-title">Requirements</div><ul>{(workspace.prd.content.requirements as string[] ?? []).map((value) => <li key={value}>{value}</li>)}</ul>
                <div className="section-title">Acceptance criteria</div><ul>{(workspace.prd.content.acceptance_criteria as string[] ?? []).map((value) => <li key={value}>{value}</li>)}</ul>
                <div className="section-title">Success metrics</div><ul>{(workspace.prd.content.success_metrics as string[] ?? []).map((value) => <li key={value}>{value}</li>)}</ul>
                <div className="ticket-actions"><button className="primary-button" disabled={role !== "STAKEHOLDER" || workspace.prd.status !== "DRAFT" || busy} onClick={approvePrd}>{role === "STAKEHOLDER" ? <Check size={14} /> : null} Approve PRD</button>{role !== "STAKEHOLDER" && <span className="muted">Stakeholder role required</span>}</div>
              </div> : <p className="muted">A structured PRD will appear here after requirements are clear enough to draft.</p>
            )}
            {activeTab === "Tickets & PRs" && (
              workspace?.tickets.length ? workspace.tickets.map((ticket) => <div className="ticket-card" key={ticket.id}>
                <div className="ticket-header"><span className="ticket-title">{ticket.title}</span><span className="status-pill">{ticket.status}</span></div>
                <p>{ticket.type}{ticket.escalation_notes ? ` · ${ticket.escalation_notes}` : ""}</p>
                <div className="ticket-actions">
                  {ticket.pr_url && <a className="link" href={ticket.pr_url} target="_blank" rel="noreferrer"><GitPullRequest size={13} /> Open GitHub PR</a>}
                  {ticket.status === "PR_OPENED_PENDING_REVIEW" && <button className="secondary-button" disabled={role !== "ENGINEER" || busy} onClick={() => approveTicket(ticket.id)}>{role === "ENGINEER" ? <Check size={13} /> : null} Approve &amp; Close</button>}
                  {ticket.status === "DIFF_SAVED" && <span className="muted">Local diff saved in ticket record; configure GitHub credentials to publish a PR.</span>}
                </div>
              </div>) : <p className="muted">No tickets or pull requests for this session yet.</p>
            )}
            {activeTab === "Audit Log" && (
              workspace?.audit_logs.length ? workspace.audit_logs.map((entry) => <div className="audit-row" key={entry.id}>
                <span className="audit-action">{entry.tool_name ?? entry.action}</span><span className="audit-summary">{entry.output_summary}</span><span className="audit-role">{entry.user_role ?? "SYSTEM"}<br />{entry.created_at}</span>
              </div>) : <p className="muted">Auditable decisions, tool invocations and role-based approvals will appear here.</p>
            )}
          </div>
        </div>
      </section>
    </main>
  );
}
