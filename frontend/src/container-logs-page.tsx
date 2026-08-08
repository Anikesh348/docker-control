import { useEffect, useMemo, useRef, useState } from "react";
import { apiPath, appPath } from "./paths";

type LogsResponse = {
  container_id: string;
  tail: number;
  logs: string;
};

type LogEvent = {
  container_id: string;
  chunk: string;
};

type TooltipState = {
  text: string;
  x: number;
  y: number;
  placement: "top" | "bottom";
};

const dockerTimestampPattern =
  /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+\-]\d{2}:\d{2}))\s?(.*)$/;

const localFormatter = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

function toLocalDisplay(value: Date) {
  return localFormatter.format(value).replace(",", "");
}

function formatLogTimestamps(rawLogs: string) {
  if (!rawLogs) {
    return "";
  }

  return rawLogs
    .split("\n")
    .map((line) => {
      const match = dockerTimestampPattern.exec(line);
      if (!match) {
        return line;
      }

      const timestamp = match[1];
      const message = match[2] ?? "";
      const logDate = new Date(timestamp);
      if (Number.isNaN(logDate.getTime())) {
        return line;
      }

      return `${toLocalDisplay(logDate)} ${message}`.trimEnd();
    })
    .join("\n");
}

function HomeIcon() {
  return (
    <svg aria-hidden="true" className="icon" fill="none" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" viewBox="0 0 24 24">
      <path d="m3 11 9-8 9 8M5 10v10h5v-6h4v6h5V10" />
    </svg>
  );
}

function tooltipPosition(element: Element, text: string): TooltipState {
  const rect = element.getBoundingClientRect();
  const edgePadding = 8;
  const halfWidth = Math.min(120, Math.max(0, (window.innerWidth - edgePadding * 2) / 2));
  const placement = rect.top < 44 ? "bottom" : "top";
  return {
    text,
    x: Math.min(Math.max(rect.left + rect.width / 2, edgePadding + halfWidth), window.innerWidth - edgePadding - halfWidth),
    y: placement === "top" ? rect.top : rect.bottom,
    placement,
  };
}

function ViewportTooltip({ tooltip }: { tooltip: TooltipState | null }) {
  if (!tooltip) {
    return null;
  }

  return (
    <div
      className={`viewport-tooltip ${tooltip.placement}`}
      role="tooltip"
      style={{ left: tooltip.x, top: tooltip.y }}
    >
      {tooltip.text}
    </div>
  );
}

export function ContainerLogsPage({ containerId }: { containerId: string }) {
  const searchParams = new URLSearchParams(window.location.search);
  const containerName = searchParams.get("name") ?? containerId;
  const logsShellRef = useRef<HTMLDivElement | null>(null);

  const [tail, setTail] = useState("200");
  const [streamRestartKey, setStreamRestartKey] = useState(0);
  const [logFilter, setLogFilter] = useState("");
  const [logs, setLogs] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState("");
  const [tooltip, setTooltip] = useState<TooltipState | null>(null);

  useEffect(() => {
    function showTooltip(event: Event) {
      const target = event.target;
      if (!(target instanceof Element)) {
        return;
      }

      const tooltipTarget = target.closest<HTMLElement>("[data-tooltip]");
      const tooltipText = tooltipTarget?.dataset.tooltip?.trim();
      if (!tooltipTarget || !tooltipText || tooltipTarget.matches(":disabled")) {
        setTooltip(null);
        return;
      }

      setTooltip(tooltipPosition(tooltipTarget, tooltipText));
    }

    function hideTooltip() {
      setTooltip(null);
    }

    document.addEventListener("pointerover", showTooltip);
    document.addEventListener("focusin", showTooltip);
    document.addEventListener("pointerout", hideTooltip);
    document.addEventListener("focusout", hideTooltip);
    window.addEventListener("scroll", hideTooltip, true);
    window.addEventListener("resize", hideTooltip);

    return () => {
      document.removeEventListener("pointerover", showTooltip);
      document.removeEventListener("focusin", showTooltip);
      document.removeEventListener("pointerout", hideTooltip);
      document.removeEventListener("focusout", hideTooltip);
      window.removeEventListener("scroll", hideTooltip, true);
      window.removeEventListener("resize", hideTooltip);
    };
  }, []);

  async function loadLogs() {
    setLoading(true);
    try {
      const response = await fetch(
        apiPath(
          `/api/containers/${containerId}/logs?tail=${encodeURIComponent(tail)}`
        ),
        { cache: "no-store" },
      );
      if (!response.ok) {
        throw new Error(`Backend responded with ${response.status}`);
      }
      const payload = (await response.json()) as LogsResponse;
      setLogs(payload.logs ?? "");
      setLastUpdated(toLocalDisplay(new Date()));
      setError(null);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Unknown error";
      setError(`Unable to load logs. ${message}`);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    setLogs("");
    setError(null);
    setLoading(true);
    const eventSource = new EventSource(
      apiPath(
        `/api/containers/${containerId}/logs/stream?tail=${encodeURIComponent(tail)}`
      ),
    );

    eventSource.addEventListener("log", (event) => {
      const payload = JSON.parse(event.data) as LogEvent;
      setLogs((current) => `${current}${payload.chunk ?? ""}`);
      setLastUpdated(toLocalDisplay(new Date()));
      setError(null);
      setLoading(false);
    });

    eventSource.addEventListener("error", (event) => {
      if (event instanceof MessageEvent && event.data) {
        const payload = JSON.parse(event.data) as { message?: string };
        setError(`Unable to stream logs. ${payload.message ?? "Unknown error"}`);
      } else {
        setError("Live log stream disconnected. Reconnecting...");
      }
      setLoading(false);
    });

    eventSource.onerror = () => {
      setError("Live log stream disconnected. Reconnecting...");
      setLoading(false);
    };

    return () => eventSource.close();
  }, [containerId, tail, streamRestartKey]);

  const formattedLogs = useMemo(() => formatLogTimestamps(logs), [logs]);
  const visibleLogs = useMemo(() => {
    const query = logFilter.trim().toLowerCase();
    if (!query) {
      return formattedLogs;
    }

    return formattedLogs
      .split("\n")
      .filter((line) => line.toLowerCase().includes(query))
      .join("\n");
  }, [formattedLogs, logFilter]);

  useEffect(() => {
    if (!logsShellRef.current) {
      return;
    }
    logsShellRef.current.scrollTop = logsShellRef.current.scrollHeight;
  }, [visibleLogs, loading]);

  return (
    <main className="page logs-page dozzle-page">
      <header className="dozzle-header">
        <div className="brand-lockup">
          <img alt="" className="brand-logo" src="/favicon.svg" />
          <div>
            <p className="dozzle-title">Docklight</p>
            <h1>{containerName}</h1>
          </div>
        </div>
        <div className="toolbar-meta header-meta">
          <span className="host-chip">local docker</span>
          <span>ID {containerId.slice(0, 12)}</span>
          <span>{lastUpdated ? `Updated ${lastUpdated}` : "Waiting for data"}</span>
        </div>
      </header>

      <section className="panel logs-panel">
        <div className="toolbar">
          <div className="toolbar-actions">
            <label className="search log-filter">
              <span className="search-label">Filter logs</span>
              <input
                type="search"
                value={logFilter}
                onChange={(event) => setLogFilter(event.target.value)}
                placeholder="error, warn, request id"
                aria-label="Filter logs"
              />
            </label>
            <label className="search">
              <span className="search-label">Tail lines</span>
              <input
                type="number"
                min={1}
                max={5000}
                value={tail}
                onChange={(event) => setTail(event.target.value)}
                aria-label="Tail lines"
              />
            </label>
            <button className="refresh" onClick={() => setStreamRestartKey((value) => value + 1)} disabled={loading}>
              {loading ? "Refreshing..." : "Refresh"}
            </button>
            <a className="has-tooltip page-button" href={appPath("/")} aria-label="Back to dashboard" data-tooltip="Back to dashboard" title="Back to dashboard">
              <HomeIcon />
            </a>
          </div>
        </div>

        {error ? <div className="error">{error}</div> : null}
        {!error && !visibleLogs ? <div className="empty">No logs matched this view.</div> : null}

        <div ref={logsShellRef} className="logs-shell">
          <div className="terminal-bar" aria-hidden="true">
            <span />
            <span />
            <span />
          </div>
          <pre className="logs-output">{visibleLogs}</pre>
        </div>
      </section>
      <ViewportTooltip tooltip={tooltip} />
    </main>
  );
}
