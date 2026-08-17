import { useEffect, useMemo, useRef, useState } from "react";
import { apiPath } from "./paths";

type Host = { id: string; name: string; status: string; online?: boolean; message?: string };
type Source = {
  id: string;
  type: "container" | "journal";
  name: string;
  service?: string;
  image?: string;
  project?: string;
  state: string;
  status: string;
  capabilities?: string[];
};
type SelectedSource = { host: Host; source: Source };
type HostSources = Record<string, Source[]>;
type SourceFilter = "all" | "container" | "journal" | "attention";
type ContainerAction = "start" | "stop" | "restart" | "pull-latest" | "rebuild" | "delete";

const timestampPattern = /^(\d{4}-\d{2}-\d{2}(?:T|\s)\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+\-]\d{2}:?\d{2})?)\s?(.*)$/;
const localFormatter = new Intl.DateTimeFormat(undefined, { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

function Icon({ name }: { name: "search" | "refresh" | "chevron" | "server" | "box" | "service" | "pause" | "play" | "wrap" | "copy" | "download" | "clear" | "home" | "more" }) {
  const paths = {
    search: <><circle cx="11" cy="11" r="7" /><path d="m20 20-4-4" /></>,
    refresh: <><path d="M20 11a8 8 0 0 0-14.8-4M4 4v6h6M4 13a8 8 0 0 0 14.8 4M20 20v-6h-6" /></>,
    chevron: <path d="m9 18 6-6-6-6" />,
    server: <><rect x="3" y="4" width="18" height="6" rx="2" /><rect x="3" y="14" width="18" height="6" rx="2" /><path d="M7 7h.01M7 17h.01" /></>,
    box: <><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9" /></>,
    service: <><path d="M4 5h16M4 12h16M4 19h16" /><circle cx="7" cy="5" r="1" /><circle cx="7" cy="12" r="1" /><circle cx="7" cy="19" r="1" /></>,
    pause: <><path d="M9 5v14M15 5v14" /></>, play: <path d="m8 5 11 7-11 7z" />,
    wrap: <><path d="M4 7h12a4 4 0 0 1 0 8H8" /><path d="m11 12-3 3 3 3" /></>,
    copy: <><rect x="8" y="8" width="11" height="11" rx="2" /><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3" /></>,
    download: <><path d="M12 3v12m0 0 5-5m-5 5-5-5M5 21h14" /></>,
    clear: <><path d="m3 15 7-7 6 6-7 7H5zM14 4l6 6-4 4-6-6z" /></>,
    home: <><path d="m3 11 9-8 9 8M5 10v10h14V10" /></>, more: <><circle cx="5" cy="12" r="1" /><circle cx="12" cy="12" r="1" /><circle cx="19" cy="12" r="1" /></>,
  };
  return <svg aria-hidden="true" className="fleet-icon" fill="none" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.8" viewBox="0 0 24 24">{paths[name]}</svg>;
}

function formatLogTimestamps(raw: string) {
  return raw.split("\n").map((line) => {
    const match = timestampPattern.exec(line);
    if (!match) return line;
    const parsed = new Date(match[1].replace(" ", "T"));
    return Number.isNaN(parsed.getTime()) ? line : `${localFormatter.format(parsed).replace(",", "")} ${match[2] ?? ""}`.trimEnd();
  }).join("\n");
}
function sourceKey(hostId: string, source: Source) { return `${hostId}:${source.type}:${source.id}`; }
function sourceLabel(source: Source) { return source.type === "journal" ? source.service ?? source.id : source.name; }
function sourceDetail(source: Source) { return source.type === "journal" ? source.name : [source.project, source.image].filter(Boolean).join(" · ") || source.status; }
function isHealthy(source: Source) { return source.state === "running" || source.state === "active"; }
function sourceMatches(source: Source, filter: SourceFilter) { return filter === "all" || source.type === filter || (filter === "attention" && !isHealthy(source)); }

export function FleetDashboard() {
  const [hosts, setHosts] = useState<Host[]>([]);
  const [sourcesByHost, setSourcesByHost] = useState<HostSources>({});
  const [selected, setSelected] = useState<SelectedSource | null>(null);
  const [collapsedHosts, setCollapsedHosts] = useState<Record<string, boolean>>({});
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>("all");
  const [tail, setTail] = useState("250");
  const [filter, setFilter] = useState("");
  const [logs, setLogs] = useState("");
  const [loading, setLoading] = useState(true);
  const [streaming, setStreaming] = useState(false);
  const [paused, setPaused] = useState(false);
  const [wrapLines, setWrapLines] = useState(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [streamKey, setStreamKey] = useState(0);
  const logShellRef = useRef<HTMLDivElement | null>(null);
  const pausedBuffer = useRef("");
  const pausedRef = useRef(false);
  const initializedHostCollapse = useRef(false);

  async function refreshFleet() {
    setLoading(true);
    try {
      const response = await fetch(apiPath("/api/fleet/hosts"), { cache: "no-store" });
      if (!response.ok) throw new Error(`Hub responded with ${response.status}`);
      const nextHosts = ((await response.json()) as { hosts?: Host[] }).hosts ?? [];
      setHosts(nextHosts);
      if (!initializedHostCollapse.current) {
        const compactViewport = window.matchMedia("(max-width: 760px)").matches;
        setCollapsedHosts(Object.fromEntries(nextHosts.map((host) => [host.id, !compactViewport])));
        initializedHostCollapse.current = true;
      }
      const entries = await Promise.all(nextHosts.map(async (host) => {
        if (host.online === false) return [host.id, []] as const;
        const sourceResponse = await fetch(apiPath(`/api/fleet/hosts/${encodeURIComponent(host.id)}/sources`), { cache: "no-store" });
        if (!sourceResponse.ok) return [host.id, []] as const;
        return [host.id, ((await sourceResponse.json()) as { sources?: Source[] }).sources ?? []] as const;
      }));
      const nextSources: HostSources = Object.fromEntries(entries);
      setSourcesByHost(nextSources);
      setSelected((current) => {
        if (!current) return null;
        const host = nextHosts.find((item) => item.id === current.host.id);
        const source = nextSources[current.host.id]?.find((item) => sourceKey(current.host.id, item) === sourceKey(current.host.id, current.source));
        return host && source ? { host, source } : null;
      });
      setError(null);
    } catch (err) { setError(`Unable to load fleet. ${err instanceof Error ? err.message : "Unknown error"}`); }
    finally { setLoading(false); }
  }

  useEffect(() => { void refreshFleet(); const timer = window.setInterval(() => void refreshFleet(), 15000); return () => window.clearInterval(timer); }, []);
  useEffect(() => {
    if (!selected) { setLogs(""); setStreaming(false); return; }
    setLogs(""); pausedBuffer.current = ""; setError(null); setStreaming(true);
    const params = new URLSearchParams({ source_type: selected.source.type, source_id: selected.source.id, tail });
    const stream = new EventSource(apiPath(`/api/fleet/hosts/${encodeURIComponent(selected.host.id)}/logs/stream?${params}`));
    stream.addEventListener("log", (event) => {
      const chunk = (JSON.parse(event.data) as { chunk?: string }).chunk ?? "";
      if (pausedRef.current) pausedBuffer.current += chunk; else setLogs((current) => `${current}${chunk}`);
      setStreaming(true); setError(null);
    });
    stream.addEventListener("error", (event) => { if (event instanceof MessageEvent && event.data) setError((JSON.parse(event.data) as { message?: string }).message ?? "Log stream failed."); setStreaming(false); });
    stream.onerror = () => { setError("Live stream disconnected. Reconnecting…"); setStreaming(false); };
    return () => stream.close();
  }, [selected?.host.id, selected?.source.id, selected?.source.type, tail, streamKey]);

  function togglePause() {
    if (paused && pausedBuffer.current) { setLogs((current) => `${current}${pausedBuffer.current}`); pausedBuffer.current = ""; }
    pausedRef.current = !paused;
    setPaused(!paused);
  }

  const normalizedSearch = search.trim().toLowerCase();
  const filteredSources = useMemo(() => Object.fromEntries(hosts.map((host) => [host.id, (sourcesByHost[host.id] ?? []).filter((source) => {
    if (!sourceMatches(source, sourceFilter)) return false;
    if (!normalizedSearch) return true;
    return [host.name, source.name, source.id, source.service, source.image, source.project, source.state].filter(Boolean).join(" ").toLowerCase().includes(normalizedSearch);
  })])), [hosts, normalizedSearch, sourceFilter, sourcesByHost]);
  const visibleLogs = useMemo(() => { const formatted = formatLogTimestamps(logs); const query = filter.trim().toLowerCase(); return query ? formatted.split("\n").filter((line) => line.toLowerCase().includes(query)).join("\n") : formatted; }, [filter, logs]);
  useEffect(() => { if (autoScroll && !paused && logShellRef.current) logShellRef.current.scrollTop = logShellRef.current.scrollHeight; }, [autoScroll, paused, visibleLogs]);

  const allSources = Object.values(sourcesByHost).flat();
  const totalSources = allSources.length;
  const runningSources = allSources.filter(isHealthy).length;
  const containerCount = allSources.filter((source) => source.type === "container").length;
  const serviceCount = totalSources - containerCount;
  const attentionCount = totalSources - runningSources;
  const inventoryReady = !loading && totalSources > 0;

  function selectSource(host: Host, source: Source) { setSelected({ host, source }); setCollapsedHosts((current) => ({ ...current, [host.id]: false })); setMobileSidebarOpen(false); setNotice(null); }
  function selectHost(host: Host) { const first = (sourcesByHost[host.id] ?? [])[0]; if (first) selectSource(host, first); }
  async function copyLogs() {
    try {
      await navigator.clipboard.writeText(visibleLogs);
    } catch {
      const input = document.createElement("textarea");
      input.value = visibleLogs;
      input.style.position = "fixed";
      input.style.opacity = "0";
      document.body.appendChild(input);
      input.select();
      document.execCommand("copy");
      input.remove();
    }
    setNotice("Visible logs copied to clipboard.");
  }
  function downloadLogs() { if (!selected) return; const link = document.createElement("a"); link.href = URL.createObjectURL(new Blob([visibleLogs], { type: "text/plain" })); link.download = `${selected.host.id}-${sourceLabel(selected.source)}.log`; link.click(); URL.revokeObjectURL(link.href); }
  async function runAction(action: ContainerAction) {
    if (!selected || selected.source.type !== "container") return;
    if (action === "delete" && !window.confirm(`Delete ${selected.source.name}? This cannot be undone.`)) return;
    setBusyAction(action);
    try {
      const response = await fetch(apiPath(`/api/fleet/hosts/${encodeURIComponent(selected.host.id)}/containers/${encodeURIComponent(selected.source.id)}/${action}`), { method: "POST" });
      if (!response.ok) { const payload = (await response.json().catch(() => null)) as { detail?: string } | null; throw new Error(payload?.detail ?? `Action failed with ${response.status}`); }
      setNotice(`${action.replace("-", " ")} completed for ${selected.source.name}.`); setError(null); await refreshFleet();
    } catch (err) { setError(`Unable to ${action}. ${err instanceof Error ? err.message : "Unknown error"}`); }
    finally { setBusyAction(null); }
  }

  return <main className="fleet-page modern-fleet">
    <button className={`fleet-backdrop ${mobileSidebarOpen ? "visible" : ""}`} aria-label="Close navigation" onClick={() => setMobileSidebarOpen(false)} />
    <aside className={`fleet-sidebar ${mobileSidebarOpen ? "mobile-open" : ""}`} aria-label="Fleet source picker">
      <div className="fleet-brand"><div className="brand-mark"><img alt="" src="/favicon.svg" /></div><div><strong>Docker Control</strong><span>Fleet workspace</span></div><span className="fleet-version">LIVE</span><button className="fleet-mobile-close" aria-label="Close source picker" onClick={() => setMobileSidebarOpen(false)}>×</button></div>
      <div className="fleet-search-area"><label className="fleet-search-box"><Icon name="search" /><input aria-label="Search fleet" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search hosts and sources" />{search ? <button aria-label="Clear search" onClick={() => setSearch("")}>×</button> : null}</label>
        <div className="fleet-filter-tabs">{(["all", "container", "journal", "attention"] as SourceFilter[]).map((value) => <button className={sourceFilter === value ? "active" : ""} key={value} onClick={() => setSourceFilter(value)}>{value === "container" ? "Docker" : value === "journal" ? "Services" : value}</button>)}</div>
      </div>
      <nav className="fleet-tree" aria-label="Fleet sources">
        {hosts.map((host) => { const sources = filteredSources[host.id] ?? []; const allHostSources = sourcesByHost[host.id] ?? []; const collapsed = collapsedHosts[host.id] && !normalizedSearch; return <section className="fleet-host-group" key={host.id}>
          <button className={`fleet-host-heading ${collapsed ? "collapsed" : ""}`} onClick={() => setCollapsedHosts((current) => ({ ...current, [host.id]: !current[host.id] }))}><Icon name="chevron" /><span className={`status-dot ${host.online === false ? "" : "running"}`} /><strong>{host.name}</strong><span className="host-kind">{loading && allHostSources.length === 0 ? "Discovering" : allHostSources.some((source) => source.type === "container") ? "Docker" : "Linux"}</span><span className="source-count">{loading && allHostSources.length === 0 ? "…" : sources.length}</span></button>
          {host.online === false ? <p className="fleet-host-error">{host.message ?? "Agent unavailable"}</p> : null}
          <div className={`fleet-host-sources ${collapsed ? "collapsed" : ""}`}>{sources.map((source) => { const active = selected && sourceKey(host.id, source) === sourceKey(selected.host.id, selected.source); return <button className={`fleet-source ${active ? "active" : ""}`} key={sourceKey(host.id, source)} onClick={() => selectSource(host, source)} title={sourceDetail(source)}><span className={`source-kind ${source.type}`}><Icon name={source.type === "container" ? "box" : "service"} /></span><span className="source-copy"><strong>{sourceLabel(source)}</strong><small>{sourceDetail(source)}</small></span><span className={`status-dot ${isHealthy(source) ? "running" : ""}`} /></button>; })}{sources.length === 0 && (normalizedSearch || sourceFilter !== "all") ? <span className="no-source-match">No matches</span> : null}</div>
        </section>; })}
      </nav>
      <footer className="fleet-sidebar-footer"><span className={`status-dot ${hosts.every((host) => host.online !== false) ? "running" : ""}`} /><span>{hosts.filter((host) => host.online !== false).length} of {hosts.length} hosts online</span><button title="Refresh fleet" onClick={() => void refreshFleet()}><Icon name="refresh" /></button></footer>
    </aside>

    <section className="fleet-content">
      <header className="fleet-header"><div className="fleet-title-wrap"><button className="mobile-nav-button" aria-expanded={mobileSidebarOpen} aria-label="Choose a host, container, or service" onClick={() => setMobileSidebarOpen(true)}><Icon name="server" /><span>Sources</span></button><div><p>{selected ? `${selected.host.name} / ${selected.source.type === "container" ? "Containers" : "Services"}` : "Infrastructure"}</p><h1>{selected ? sourceLabel(selected.source) : "Fleet overview"}</h1></div></div><div className="fleet-summary"><span className={`live-pill ${streaming && !paused ? "active" : paused ? "paused" : ""}`}><i />{paused ? "Paused" : streaming ? "Live" : "Idle"}</span><button className="icon-button" title="Refresh fleet" onClick={() => void refreshFleet()} disabled={loading}><Icon name="refresh" /></button></div></header>
      {notice ? <div className="fleet-toast notice">{notice}<button onClick={() => setNotice(null)}>×</button></div> : null}{error ? <div className="fleet-toast error">{error}<button onClick={() => setError(null)}>×</button></div> : null}

      {!selected ? <div className="fleet-overview">
        <section className="overview-hero"><div><span className="eyebrow">System status</span><h2>{!inventoryReady ? "Discovering fleet sources…" : attentionCount === 0 ? "Everything looks healthy" : `${attentionCount} sources need attention`}</h2><p>Live logs from Docker containers and system services across your private fleet.</p></div><div className="health-ring"><strong>{hosts.filter((host) => host.online !== false).length}/{hosts.length}</strong><span>hosts online</span></div></section>
        <div className="fleet-stat-grid"><article><span className="stat-icon hosts"><Icon name="server" /></span><div><strong>{hosts.length || "—"}</strong><span>Connected hosts</span></div></article><article><span className="stat-icon containers"><Icon name="box" /></span><div><strong>{inventoryReady ? containerCount : "—"}</strong><span>Containers</span></div></article><article><span className="stat-icon services"><Icon name="service" /></span><div><strong>{inventoryReady ? serviceCount : "—"}</strong><span>System services</span></div></article><article><span className={`stat-icon ${attentionCount ? "attention" : "healthy"}`}><span className="status-dot running" /></span><div><strong>{inventoryReady ? `${runningSources}/${totalSources}` : "—"}</strong><span>Sources active</span></div></article></div>
        <section className="host-grid-section"><div className="section-heading"><div><span className="eyebrow">Inventory</span><h2>Hosts</h2></div><span>Updated automatically every 15 seconds</span></div><div className="fleet-host-cards">{hosts.map((host) => { const sources = sourcesByHost[host.id] ?? []; const hostReady = !loading || sources.length > 0; const containers = sources.filter((source) => source.type === "container").length; const services = sources.length - containers; return <button className="fleet-card" key={host.id} onClick={() => selectHost(host)} disabled={!hostReady}><div className="fleet-card-head"><span className="host-card-icon"><Icon name="server" /></span><div><strong>{host.name}</strong><span>{!hostReady ? "Discovering sources" : containers ? "Docker host" : "Linux host"}</span></div><span className={`health-badge ${host.online === false ? "offline" : ""}`}>{host.online === false ? "Offline" : "Online"}</span></div><div className="fleet-card-stats"><div><strong>{hostReady ? sources.length : "—"}</strong><span>Sources</span></div><div><strong>{hostReady ? containers : "—"}</strong><span>Containers</span></div><div><strong>{hostReady ? services : "—"}</strong><span>Services</span></div></div><div className="fleet-card-foot"><span>{hostReady ? `${sources.filter(isHealthy).length} active` : "Loading…"}</span><span>{hostReady ? "Open logs →" : "Please wait"}</span></div></button>; })}</div></section>
      </div> : <div className="fleet-log-view">
        <section className="source-summary"><div className="source-summary-main"><span className={`source-kind large ${selected.source.type}`}><Icon name={selected.source.type === "container" ? "box" : "service"} /></span><div><div className="source-heading"><strong>{sourceLabel(selected.source)}</strong><span className={`source-state ${isHealthy(selected.source) ? "healthy" : ""}`}><i />{selected.source.state}</span></div><p>{sourceDetail(selected.source)}</p></div></div><dl><div><dt>Host</dt><dd>{selected.host.name}</dd></div><div><dt>Type</dt><dd>{selected.source.type === "container" ? "Docker container" : "systemd service"}</dd></div><div><dt>Status</dt><dd>{selected.source.status}</dd></div></dl>
          {selected.source.type === "container" && selected.source.capabilities?.includes("control") ? <div className="source-actions"><button onClick={() => void runAction(selected.source.state === "running" ? "stop" : "start")} disabled={busyAction !== null}>{selected.source.state === "running" ? "Stop" : "Start"}</button><button className="primary" onClick={() => void runAction("restart")} disabled={busyAction !== null}>Restart</button><details><summary><Icon name="more" /></summary><div>{(["pull-latest", "rebuild", "delete"] as ContainerAction[]).map((action) => <button className={action === "delete" ? "danger-button" : ""} key={action} onClick={() => void runAction(action)}>{action.replace("-", " ")}</button>)}</div></details></div> : null}
        </section>
        <div className="fleet-log-toolbar"><div className="toolbar-left"><strong>Live logs</strong><span className={`stream-indicator ${streaming && !paused ? "active" : ""}`}><i />{paused ? "Buffering" : streaming ? "Streaming" : "Disconnected"}</span></div><label className="log-search"><Icon name="search" /><input aria-label="Filter logs" value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="Filter visible logs…" />{filter ? <button onClick={() => setFilter("")}>×</button> : null}</label><div className="toolbar-controls"><label className="tail-select"><span>Lines</span><select value={tail} onChange={(event) => setTail(event.target.value)}><option value="100">100</option><option value="250">250</option><option value="500">500</option><option value="1000">1,000</option><option value="5000">5,000</option></select></label><button className={paused ? "active" : ""} title={paused ? "Resume stream" : "Pause stream"} onClick={togglePause}><Icon name={paused ? "play" : "pause"} /></button><button className={wrapLines ? "active" : ""} title="Toggle line wrapping" onClick={() => setWrapLines((value) => !value)}><Icon name="wrap" /></button><button title="Copy visible logs" onClick={() => void copyLogs()}><Icon name="copy" /></button><button title="Download visible logs" onClick={downloadLogs}><Icon name="download" /></button><button title="Clear display" onClick={() => setLogs("")}><Icon name="clear" /></button></div></div>
        <div className="logs-shell fleet-logs-shell" ref={logShellRef} onScroll={(event) => { const node = event.currentTarget; setAutoScroll(node.scrollHeight - node.scrollTop - node.clientHeight < 48); }}><div className="terminal-bar"><div><span /><span /><span /></div><span className="terminal-title">{selected.host.name} — {sourceLabel(selected.source)}</span><span className="terminal-meta">{visibleLogs ? `${visibleLogs.split("\n").length.toLocaleString()} lines` : "Waiting"}</span></div><pre className={`logs-output ${wrapLines ? "wrap" : "nowrap"}`}>{visibleLogs || (streaming ? "Waiting for new log entries…" : "No logs received.")}</pre>{!autoScroll ? <button className="jump-latest" onClick={() => { setAutoScroll(true); if (logShellRef.current) logShellRef.current.scrollTop = logShellRef.current.scrollHeight; }}>Jump to latest ↓</button> : null}</div>
      </div>}
    </section>
  </main>;
}
