"use client";

import type { CSSProperties, KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent } from "react";
import { useEffect, useMemo, useRef, useState } from "react";
import { apiPath, appPath } from "../src/paths";

type ContainerPort = {
  private_port?: number;
  public_port?: number;
  type?: string;
};

type Container = {
  id: string;
  name: string;
  image: string;
  created?: number;
  state: string;
  status: string;
  service?: string;
  project?: string;
  compose_file?: string;
  compose_working_dir?: string;
  ports: ContainerPort[];
};

type ContainersResponse = {
  containers: Container[];
};

type ContainerStats = {
  cpu_percent: number;
  memory_usage: number;
  memory_limit: number;
  memory_percent: number;
  network_rx: number;
  network_tx: number;
  block_read: number;
  block_write: number;
};

type StatsResponse = {
  container_id: string;
  stats: ContainerStats;
};

type ActionResponse = {
  message?: string;
};

type LogsResponse = {
  container_id: string;
  tail: number;
  logs: string;
};

type ContainersEvent = {
  containers: Container[];
  stats?: Record<string, ContainerStats | { error: string }>;
  timestamp: number;
};

type LogEvent = {
  container_id: string;
  chunk: string;
};

type StatsEvent = {
  container_id: string;
  stats: ContainerStats;
  timestamp: number;
};

type ContainerAction = "start" | "stop" | "restart" | "delete" | "pull-latest" | "rebuild";

type ComposeGroup = {
  key: string;
  name: string;
  detail: string;
  containers: Container[];
  runningCount: number;
  serviceCount: number;
  searchRank: number;
  activityAt: number;
};

type ResourceSortMetric = "cpu" | "memory";
type SortDirection = "asc" | "desc";

type TooltipState = {
  text: string;
  x: number;
  y: number;
  placement: "top" | "bottom";
};

const dockerTimestampPattern =
  /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+\-]\d{2}:\d{2}))\s?(.*)$/;

const localDateTimeFormatter = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

function toLocalDisplay(value: Date) {
  return localDateTimeFormatter.format(value).replace(",", "");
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

function formatPorts(ports: ContainerPort[]): string[] {
  return ports.map((port) => {
    const publicPort = port.public_port ? `${port.public_port}` : "internal";
    const privatePort = port.private_port ? `${port.private_port}` : "unknown";
    return `${publicPort} -> ${privatePort}/${port.type ?? "tcp"}`;
  });
}

function composeGroupKey(container: Container) {
  const inferred = inferComposeIdentity(container.name);
  const composeFiles = normalizeComposeFiles(container.compose_file);
  if (composeFiles.length > 0) {
    return ["compose-files", container.project ?? inferred.project ?? "", container.compose_working_dir ?? "", ...composeFiles].join(":");
  }

  const project = container.project ?? inferred.project;
  if (project && container.compose_working_dir) {
    return `compose-project-dir:${project}:${container.compose_working_dir}`;
  }

  if (project) {
    return `compose-project:${project}`;
  }

  return "standalone";
}

function composeGroupName(container: Container) {
  const inferred = inferComposeIdentity(container.name);
  return container.project ?? inferred.project ?? "Standalone containers";
}

function composeGroupDetail(container: Container) {
  const composeFiles = normalizeComposeFiles(container.compose_file);
  if (composeFiles.length > 0) {
    return composeFiles.map(formatComposeFile).join(", ");
  }

  const inferred = inferComposeIdentity(container.name);
  const project = container.project ?? inferred.project;
  return project ? "Compose project" : "Not managed by Docker Compose";
}

function normalizeComposeFile(value: string | undefined) {
  return normalizeComposeFiles(value)[0];
}

function normalizeComposeFiles(value: string | undefined) {
  return value
    ?.split(",")
    .map((item) => item.trim())
    .filter(Boolean) ?? [];
}

function formatComposeFile(value: string) {
  return value.split(/[\\/]/).filter(Boolean).pop() ?? value;
}

function containerDisplayName(container: Container) {
  return container.service ?? inferComposeIdentity(container.name).service ?? container.name;
}

function normalizeSearchText(value: string) {
  return value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

function containerSearchText(container: Container) {
  const ports = formatPorts(container.ports).join(" ");
  const composeFile = normalizeComposeFile(container.compose_file);

  return [
    containerDisplayName(container),
    container.name,
    container.image,
    container.state,
    container.status,
    container.id,
    container.id.slice(0, 12),
    container.service,
    container.project,
    composeFile,
    composeFile ? formatComposeFile(composeFile) : undefined,
    composeGroupName(container),
    composeGroupDetail(container),
    ports,
  ]
    .filter(Boolean)
    .join(" ");
}

function searchWords(value: string) {
  return normalizeSearchText(value).split(/\s+/).filter(Boolean);
}

function fieldSearchScore(value: string | undefined, weight: number, normalizedQuery: string, tokens: string[]) {
  if (!value) {
    return null;
  }

  const normalizedValue = normalizeSearchText(value);
  if (!normalizedValue) {
    return null;
  }

  const words = normalizedValue.split(/\s+/);
  let score = 0;

  if (normalizedValue === normalizedQuery) {
    score += weight * 20;
  } else if (normalizedValue.startsWith(normalizedQuery)) {
    score += weight * 14;
  } else if (normalizedValue.includes(normalizedQuery)) {
    score += weight * 8;
  }

  for (const token of tokens) {
    if (words.includes(token)) {
      score += weight * 5;
    } else if (words.some((word) => word.startsWith(token))) {
      score += weight * 4;
    } else if (normalizedValue.includes(token)) {
      score += weight * 2;
    }
  }

  return score > 0 ? score : null;
}

function containerSearchRank(container: Container, query: string) {
  const trimmedQuery = query.trim();
  if (!trimmedQuery) {
    return 0;
  }

  const normalizedQuery = normalizeSearchText(trimmedQuery);
  if (!normalizedQuery) {
    return 0;
  }

  const tokens = searchWords(trimmedQuery);
  const fields: Array<[string | undefined, number]> = [
    [containerDisplayName(container), 120],
    [container.service, 115],
    [container.name, 105],
    [container.project, 55],
    [composeGroupName(container), 50],
    [composeGroupDetail(container), 45],
    [container.image, 35],
    [container.state, 20],
    [container.status, 20],
    [container.id.slice(0, 12), 15],
    [container.id, 10],
    [formatPorts(container.ports).join(" "), 10],
  ];

  const searchableText = normalizeSearchText(containerSearchText(container));
  const allTokensMatch = tokens.every((token) => searchableText.includes(token));
  if (!allTokensMatch) {
    return null;
  }

  return fields.reduce((total, [value, weight]) => {
    return total + (fieldSearchScore(value, weight, normalizedQuery, tokens) ?? 0);
  }, 0);
}

function inferComposeIdentity(containerName: string): { project?: string; service?: string } {
  const v2Match = /^(.+)-([^-]+)-(\d+)$/.exec(containerName);
  if (v2Match) {
    return { project: v2Match[1], service: v2Match[2] };
  }

  const v1Match = /^(.+)_([^_]+)_(\d+)$/.exec(containerName);
  if (v1Match) {
    return { project: v1Match[1], service: v1Match[2] };
  }

  return {};
}

function formatBytes(value: number | undefined) {
  if (!value || value <= 0) {
    return "0 B";
  }

  const units = ["B", "KB", "MB", "GB", "TB"];
  const index = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1);
  return `${(value / 1024 ** index).toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

function formatCpuPercent(value: number | undefined) {
  if (value === undefined) {
    return "--";
  }

  return `${value.toFixed(value >= 10 ? 0 : 1)}%`;
}

function containerActivityAt(container: Container) {
  return container.created ?? 0;
}

function classifyLogLine(line: string): "error" | "warning" | "success" | "default" {
  if (/\b(error|fatal|failed|exception|traceback|panic|denied|unhealthy)\b/i.test(line)) {
    return "error";
  }

  if (/\b(warn|warning|retry|timeout|deprecated|slow|limited)\b/i.test(line)) {
    return "warning";
  }

  if (/\b(success|ready|started|listening|healthy|connected|completed|ok|200|201|204)\b/i.test(line)) {
    return "success";
  }

  return "default";
}

function Icon({ name }: { name: "play" | "stop" | "restart" | "pull" | "rebuild" | "delete" | "refresh" | "logs" | "menu" | "chevron" | "home" }) {
  const paths = {
    play: <path d="M8 5v14l11-7z" />,
    stop: <path d="M6 6h12v12H6z" />,
    restart: <path d="M20 11a8 8 0 1 0-2.34 5.66M20 11V5m0 6h-6" />,
    pull: <path d="M12 3v12m0 0 5-5m-5 5-5-5M5 21h14" />,
    rebuild: <path d="M4 7h16M7 7v13m10-13v13M4 20h16M8 3h8l4 4H4z" />,
    delete: <path d="M4 7h16M10 11v6m4-6v6M6 7l1 14h10l1-14M9 7V4h6v3" />,
    refresh: <path d="M20 11a8 8 0 0 0-14.9-4M4 5v5h5m-5 3a8 8 0 0 0 14.9 4M20 19v-5h-5" />,
    logs: <path d="M5 7h14M5 12h14M5 17h9" />,
    menu: <path d="M4 6h16M4 12h16M4 18h16" />,
    chevron: <path d="m9 18 6-6-6-6" />,
    home: <path d="m3 11 9-8 9 8M5 10v10h5v-6h4v6h5V10" />,
  };

  return (
    <svg aria-hidden="true" className="icon" fill="none" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" viewBox="0 0 24 24">
      {paths[name]}
    </svg>
  );
}

function iconTooltip(label: string, className = "") {
  void label;
  return `has-tooltip ${className}`.trim();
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

function nextSortDirection(currentMetric: ResourceSortMetric, nextMetric: ResourceSortMetric, currentDirection: SortDirection) {
  if (currentMetric !== nextMetric) {
    return "desc";
  }

  return currentDirection === "desc" ? "asc" : "desc";
}

export function ContainerDashboard() {
  const [containers, setContainers] = useState<Container[]>([]);
  const [selectedContainerId, setSelectedContainerId] = useState<string>("");
  const [isMobileSidebarOpen, setIsMobileSidebarOpen] = useState(false);
  const [isCommandPaletteOpen, setIsCommandPaletteOpen] = useState(false);
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
  const [sidebarWidth, setSidebarWidth] = useState(360);

  const [loadingContainers, setLoadingContainers] = useState(true);
  const [loadingLogs, setLoadingLogs] = useState(false);

  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [logsError, setLogsError] = useState<string | null>(null);

  const [busyAction, setBusyAction] = useState<string | null>(null);

  const [search, setSearch] = useState("");
  const [commandSearch, setCommandSearch] = useState("");
  const [activeCommandIndex, setActiveCommandIndex] = useState(0);
  const [tail, setTail] = useState("250");
  const [logStreamRestartKey, setLogStreamRestartKey] = useState(0);
  const [logFilter, setLogFilter] = useState("");
  const [logs, setLogs] = useState("");
  const [autoScroll, setAutoScroll] = useState(true);
  const [highlightLogs, setHighlightLogs] = useState(true);
  const [statsByContainer, setStatsByContainer] = useState<Record<string, ContainerStats>>({});
  const [resourceSortMetric, setResourceSortMetric] = useState<ResourceSortMetric>("cpu");
  const [resourceSortDirection, setResourceSortDirection] = useState<SortDirection>("desc");

  const [lastContainersUpdate, setLastContainersUpdate] = useState("");
  const [lastLogsUpdate, setLastLogsUpdate] = useState("");
  const [tooltip, setTooltip] = useState<TooltipState | null>(null);

  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const commandSearchInputRef = useRef<HTMLInputElement | null>(null);
  const logsShellRef = useRef<HTMLDivElement | null>(null);

  const normalizedSearch = search.trim().toLowerCase();
  const normalizedCommandSearch = commandSearch.trim().toLowerCase();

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

  const orderedContainers = useMemo(() => {
    const list = [...containers];
    list.sort((a, b) => {
      const activityDifference = containerActivityAt(b) - containerActivityAt(a);
      if (activityDifference !== 0) {
        return activityDifference;
      }

      return a.name.localeCompare(b.name);
    });
    return list;
  }, [containers]);

  const filteredContainers = useMemo(() => {
    if (!normalizedSearch) {
      return orderedContainers;
    }

    return orderedContainers
      .map((container) => ({ container, rank: containerSearchRank(container, search) }))
      .filter((entry): entry is { container: Container; rank: number } => entry.rank !== null)
      .sort((a, b) => {
        if (a.rank !== b.rank) {
          return b.rank - a.rank;
        }

        const activityDifference = containerActivityAt(b.container) - containerActivityAt(a.container);
        if (activityDifference !== 0) {
          return activityDifference;
        }

        return containerDisplayName(a.container).localeCompare(containerDisplayName(b.container));
      })
      .map(({ container }) => container);
  }, [normalizedSearch, orderedContainers, search]);

  const commandPaletteContainers = useMemo(() => {
    if (!normalizedCommandSearch) {
      return orderedContainers;
    }

    return orderedContainers
      .map((container) => ({ container, rank: containerSearchRank(container, commandSearch) }))
      .filter((entry): entry is { container: Container; rank: number } => entry.rank !== null)
      .sort((a, b) => {
        if (a.rank !== b.rank) {
          return b.rank - a.rank;
        }

        const activityDifference = containerActivityAt(b.container) - containerActivityAt(a.container);
        if (activityDifference !== 0) {
          return activityDifference;
        }

        return containerDisplayName(a.container).localeCompare(containerDisplayName(b.container));
      })
      .map(({ container }) => container);
  }, [commandSearch, normalizedCommandSearch, orderedContainers]);

  const groupedContainers = useMemo(() => {
    const groups = new Map<string, ComposeGroup>();
    for (const container of filteredContainers) {
      const key = composeGroupKey(container);
      const existing = groups.get(key);
      if (existing) {
        existing.containers.push(container);
        existing.runningCount += container.state === "running" ? 1 : 0;
        existing.serviceCount = new Set(existing.containers.map(containerDisplayName)).size;
        existing.searchRank = Math.max(existing.searchRank, normalizedSearch ? containerSearchRank(container, search) ?? 0 : 0);
        existing.activityAt = Math.max(existing.activityAt, containerActivityAt(container));
        continue;
      }

      groups.set(key, {
        key,
        name: composeGroupName(container),
        detail: composeGroupDetail(container),
        containers: [container],
        runningCount: container.state === "running" ? 1 : 0,
        serviceCount: 1,
        searchRank: normalizedSearch ? containerSearchRank(container, search) ?? 0 : 0,
        activityAt: containerActivityAt(container),
      });
    }

    return [...groups.values()].sort((a, b) => {
      if (normalizedSearch && a.searchRank !== b.searchRank) {
        return b.searchRank - a.searchRank;
      }

      if (a.activityAt !== b.activityAt) {
        return b.activityAt - a.activityAt;
      }
      return a.name.localeCompare(b.name);
    });
  }, [filteredContainers, normalizedSearch, search]);

  const selectedContainer = useMemo(() => {
    if (!selectedContainerId) {
      return null;
    }
    return orderedContainers.find((container) => container.id === selectedContainerId) ?? null;
  }, [orderedContainers, selectedContainerId]);
  const selectedStats = selectedContainer ? statsByContainer[selectedContainer.id] : undefined;

  const runningContainerCount = useMemo(
    () => orderedContainers.filter((container) => container.state === "running").length,
    [orderedContainers],
  );

  const resourceRows = useMemo(() => {
    return [...orderedContainers].sort((a, b) => {
      const aStats = statsByContainer[a.id];
      const bStats = statsByContainer[b.id];
      const aValue = resourceSortMetric === "cpu" ? aStats?.cpu_percent ?? -1 : aStats?.memory_percent ?? -1;
      const bValue = resourceSortMetric === "cpu" ? bStats?.cpu_percent ?? -1 : bStats?.memory_percent ?? -1;

      if (aValue !== bValue) {
        return resourceSortDirection === "asc" ? aValue - bValue : bValue - aValue;
      }

      const activityDifference = containerActivityAt(b) - containerActivityAt(a);
      if (activityDifference !== 0) {
        return activityDifference;
      }

      return containerDisplayName(a).localeCompare(containerDisplayName(b));
    });
  }, [orderedContainers, resourceSortDirection, resourceSortMetric, statsByContainer]);

  function showHomeView() {
    setSelectedContainerId("");
    setLogs("");
    setLogsError(null);
    setIsMobileSidebarOpen(false);
  }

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

  const visibleLogLines = useMemo(() => {
    if (!visibleLogs) {
      return [];
    }
    return visibleLogs.split("\n");
  }, [visibleLogs]);

  function isMobileViewport() {
    if (typeof window === "undefined") {
      return false;
    }
    return window.matchMedia("(max-width: 1080px)").matches;
  }

  function startSidebarResize(event: ReactPointerEvent<HTMLDivElement>) {
    if (isMobileViewport()) {
      return;
    }

    event.preventDefault();
    const startX = event.clientX;
    const startWidth = sidebarWidth;
    document.body.classList.add("resizing-sidebar");

    const onPointerMove = (moveEvent: PointerEvent) => {
      const nextWidth = Math.min(640, Math.max(340, startWidth + moveEvent.clientX - startX));
      setSidebarWidth(nextWidth);
    };

    const onPointerUp = () => {
      document.body.classList.remove("resizing-sidebar");
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerUp);
    };

    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp, { once: true });
  }

  function selectContainer(containerId: string) {
    const targetContainer = orderedContainers.find((container) => container.id === containerId);
    if (targetContainer) {
      setCollapsedGroups((current) => ({ ...current, [composeGroupKey(targetContainer)]: false }));
    }

    setSelectedContainerId(containerId);
    if (isMobileViewport()) {
      setIsMobileSidebarOpen(false);
    }
  }

  function closeCommandPalette() {
    setIsCommandPaletteOpen(false);
  }

  function selectCommandContainer(containerId: string) {
    selectContainer(containerId);
    setIsCommandPaletteOpen(false);
    setCommandSearch("");
  }

  function handleCommandKeyDown(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveCommandIndex((current) => Math.min(commandPaletteContainers.length - 1, current + 1));
      return;
    }

    if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveCommandIndex((current) => Math.max(0, current - 1));
      return;
    }

    if (event.key === "Home") {
      event.preventDefault();
      setActiveCommandIndex(0);
      return;
    }

    if (event.key === "End") {
      event.preventDefault();
      setActiveCommandIndex(Math.max(0, commandPaletteContainers.length - 1));
      return;
    }

    if (event.key === "Enter") {
      event.preventDefault();
      const targetContainer = commandPaletteContainers[activeCommandIndex];
      if (targetContainer) {
        selectCommandContainer(targetContainer.id);
      }
      return;
    }

    if (event.key === "Escape") {
      event.preventDefault();
      closeCommandPalette();
    }
  }

  function toggleComposeGroup(groupKey: string) {
    setCollapsedGroups((current) => ({ ...current, [groupKey]: !current[groupKey] }));
  }

  async function loadContainers(preferredName?: string) {
    setLoadingContainers(true);
    try {
      const response = await fetch(apiPath("/api/containers"), {
        cache: "no-store",
      });
      if (!response.ok) {
        throw new Error(`Backend responded with ${response.status}`);
      }

      const payload = (await response.json()) as ContainersResponse;
      const nextContainers = payload.containers ?? [];
      setContainers(nextContainers);
      void loadStats(nextContainers);
      setLastContainersUpdate(new Date().toLocaleTimeString());
      setError(null);

      setSelectedContainerId((currentSelectedId) => {
        if (preferredName) {
          const renamedTarget = nextContainers.find((item) => item.name === preferredName);
          if (renamedTarget) {
            return renamedTarget.id;
          }
        }

        if (currentSelectedId && nextContainers.some((item) => item.id === currentSelectedId)) {
          return currentSelectedId;
        }

        return "";
      });
    } catch (err) {
      const message = err instanceof Error ? err.message : "Unknown error";
      setError(`Unable to load containers. ${message}`);
    } finally {
      setLoadingContainers(false);
    }
  }

  async function loadLogs(containerId: string, tailLines: string) {
    if (!containerId) {
      setLogs("");
      setLogsError(null);
      return;
    }

    setLoadingLogs(true);
    try {
      const response = await fetch(
        apiPath(
          `/api/containers/${containerId}/logs?tail=${encodeURIComponent(tailLines)}`
        ),
        { cache: "no-store" },
      );
      if (!response.ok) {
        throw new Error(`Backend responded with ${response.status}`);
      }

      const payload = (await response.json()) as LogsResponse;
      setLogs(payload.logs ?? "");
      setLastLogsUpdate(toLocalDisplay(new Date()));
      setLogsError(null);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Unknown error";
      setLogsError(`Unable to load logs. ${message}`);
    } finally {
      setLoadingLogs(false);
    }
  }

  async function loadStats(containersToUpdate: Container[]) {
    const runningContainers = containersToUpdate.filter((container) => container.state === "running");
    if (runningContainers.length === 0) {
      setStatsByContainer({});
      return;
    }

    const statsEntries = await Promise.all(
      runningContainers.map(async (container) => {
        try {
          const response = await fetch(
            apiPath(`/api/containers/${container.id}/stats`),
            { cache: "no-store" }
          );
          if (!response.ok) {
            return null;
          }
          const payload = (await response.json()) as StatsResponse;
          return [container.id, payload.stats] as const;
        } catch {
          return null;
        }
      }),
    );

    setStatsByContainer(Object.fromEntries(statsEntries.filter((entry): entry is readonly [string, ContainerStats] => entry !== null)));
  }

  async function runAction(container: Container, action: ContainerAction) {
    const actionKey = `${container.id}:${action}`;
    setBusyAction(actionKey);
    const actionLabel = action === "pull-latest" ? "pull latest image for" : action;

    try {
      const response = await fetch(apiPath(`/api/containers/${container.id}/${action}`), {
        method: "POST",
      });

      if (!response.ok) {
        const payload = await response.json().catch(() => null) as { detail?: string } | null;
        throw new Error(payload?.detail ?? `Action failed with ${response.status}`);
      }

      const contentType = response.headers.get("content-type") ?? "";
      if (contentType.includes("application/json")) {
        const payload = (await response.json()) as ActionResponse;
        setNotice(payload.message ?? null);
      } else {
        setNotice(`Container ${actionLabel} completed.`);
      }

      setError(null);
      await loadContainers(container.name);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Unknown error";
      setError(`Unable to ${actionLabel} container. ${message}`);
      setNotice(null);
    } finally {
      setBusyAction(null);
    }
  }

  useEffect(() => {
    setLoadingContainers(true);
    const eventSource = new EventSource(apiPath("/api/containers/events"));

    eventSource.addEventListener("containers", (event) => {
      const payload = JSON.parse(event.data) as ContainersEvent;
      const nextContainers = payload.containers ?? [];

      setContainers(nextContainers);
      const liveContainerIds = new Set(nextContainers.filter((container) => container.state === "running").map((container) => container.id));
      setStatsByContainer((current) =>
        Object.fromEntries(Object.entries(current).filter(([containerId]) => liveContainerIds.has(containerId))),
      );
      if (payload.stats) {
        const nextStats = Object.fromEntries(
          Object.entries(payload.stats).filter((entry): entry is [string, ContainerStats] => {
            return !("error" in entry[1]);
          }),
        );
        setStatsByContainer(nextStats);
      }
      setLastContainersUpdate(new Date((payload.timestamp ?? Date.now() / 1000) * 1000).toLocaleTimeString());
      setError(null);
      setLoadingContainers(false);

      setSelectedContainerId((currentSelectedId) => {
        if (currentSelectedId && nextContainers.some((item) => item.id === currentSelectedId)) {
          return currentSelectedId;
        }

        return "";
      });
    });

    eventSource.addEventListener("stats", (event) => {
      const payload = JSON.parse(event.data) as StatsEvent;
      setStatsByContainer((current) => ({
        ...current,
        [payload.container_id]: payload.stats,
      }));
      setLastContainersUpdate(new Date((payload.timestamp ?? Date.now() / 1000) * 1000).toLocaleTimeString());
    });

    eventSource.addEventListener("error", (event) => {
      const message =
        event instanceof MessageEvent && event.data
          ? (JSON.parse(event.data) as { message?: string }).message ?? "Live container stream disconnected."
          : "Live container stream disconnected.";
      setError(`Unable to stream containers. ${message}`);
      setLoadingContainers(false);
    });

    eventSource.onerror = () => {
      setError("Live container stream disconnected. Reconnecting...");
      setLoadingContainers(false);
    };

    return () => eventSource.close();
  }, []);

  useEffect(() => {
    const savedWidth = window.localStorage.getItem("docker-control-sidebar-width");
    if (!savedWidth) {
      return;
    }

    const parsedWidth = Number(savedWidth);
    if (Number.isFinite(parsedWidth)) {
      setSidebarWidth(Math.min(640, Math.max(340, parsedWidth)));
    }
  }, []);

  useEffect(() => {
    window.localStorage.setItem("docker-control-sidebar-width", String(sidebarWidth));
  }, [sidebarWidth]);

  useEffect(() => {
    if (!selectedContainer?.id) {
      setLogs("");
      setLogsError(null);
      return;
    }

    setLogs("");
    setLogsError(null);
    setLoadingLogs(true);
    const eventSource = new EventSource(
      apiPath(
        `/api/containers/${selectedContainer.id}/logs/stream?tail=${encodeURIComponent(tail)}`
      ),
    );

    eventSource.addEventListener("log", (event) => {
      const payload = JSON.parse(event.data) as LogEvent;
      setLogs((current) => `${current}${payload.chunk ?? ""}`);
      setLastLogsUpdate(toLocalDisplay(new Date()));
      setLogsError(null);
      setLoadingLogs(false);
    });

    eventSource.addEventListener("error", (event) => {
      if (event instanceof MessageEvent && event.data) {
        const payload = JSON.parse(event.data) as { message?: string };
        setLogsError(`Unable to stream logs. ${payload.message ?? "Unknown error"}`);
      } else {
        setLogsError("Live log stream disconnected. Reconnecting...");
      }
      setLoadingLogs(false);
    });

    eventSource.onerror = () => {
      setLogsError("Live log stream disconnected. Reconnecting...");
      setLoadingLogs(false);
    };

    return () => eventSource.close();
  }, [selectedContainer?.id, tail, logStreamRestartKey]);

  useEffect(() => {
    if (!autoScroll || !logsShellRef.current) {
      return;
    }

    const logsShell = logsShellRef.current;
    const scrollToEnd = () => {
      logsShell.scrollTop = logsShell.scrollHeight;
    };

    scrollToEnd();
    const frameId = window.requestAnimationFrame(scrollToEnd);
    const timeoutId = window.setTimeout(scrollToEnd, 60);

    return () => {
      window.cancelAnimationFrame(frameId);
      window.clearTimeout(timeoutId);
    };
  }, [autoScroll, visibleLogs, loadingLogs]);

  useEffect(() => {
    if (!isCommandPaletteOpen) {
      return;
    }

    setActiveCommandIndex(0);
    const timeoutId = window.setTimeout(() => {
      commandSearchInputRef.current?.focus();
      commandSearchInputRef.current?.select();
    }, 0);

    return () => window.clearTimeout(timeoutId);
  }, [isCommandPaletteOpen]);

  useEffect(() => {
    setActiveCommandIndex((current) => Math.min(Math.max(current, 0), Math.max(0, commandPaletteContainers.length - 1)));
  }, [commandPaletteContainers.length]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setIsCommandPaletteOpen((isOpen) => {
          if (isOpen) {
            return false;
          }

          setIsMobileSidebarOpen(false);
          return false;
        });
        return;
      }

      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setCommandSearch("");
        setIsCommandPaletteOpen(true);
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    const mediaQuery = window.matchMedia("(min-width: 1081px)");
    const onDesktop = (event: MediaQueryListEvent) => {
      if (event.matches) {
        setIsMobileSidebarOpen(false);
      }
    };

    mediaQuery.addEventListener("change", onDesktop);
    return () => mediaQuery.removeEventListener("change", onDesktop);
  }, []);

  return (
    <main className="page dozzle-page">
      <button
        aria-label="Close container list"
        className={`mobile-sidebar-backdrop ${isMobileSidebarOpen ? "visible" : ""}`}
        onClick={() => setIsMobileSidebarOpen(false)}
        type="button"
      />

      {isCommandPaletteOpen ? (
        <div className="command-palette-backdrop" onMouseDown={closeCommandPalette}>
          <section
            aria-label="Search containers"
            aria-modal="true"
            className="command-palette"
            onMouseDown={(event) => event.stopPropagation()}
            role="dialog"
          >
            <label className="command-palette-search">
              <span>Search</span>
              <input
                ref={commandSearchInputRef}
                aria-activedescendant={commandPaletteContainers[activeCommandIndex] ? `command-container-${commandPaletteContainers[activeCommandIndex].id}` : undefined}
                aria-controls="command-palette-results"
                aria-label="Search containers"
                autoComplete="off"
                onChange={(event) => {
                  setCommandSearch(event.target.value);
                  setActiveCommandIndex(0);
                }}
                onKeyDown={handleCommandKeyDown}
                placeholder="Container name, image, state, or id"
                role="combobox"
                type="search"
                value={commandSearch}
              />
            </label>

            <div className="command-palette-results" id="command-palette-results" role="listbox">
              {commandPaletteContainers.length === 0 ? (
                <div className="command-palette-empty">No containers matched the current search.</div>
              ) : null}

              {commandPaletteContainers.map((container, index) => {
                const stats = statsByContainer[container.id];
                const isRunning = container.state === "running";
                const isActive = index === activeCommandIndex;
                const isCurrent = selectedContainer?.id === container.id;

                return (
                  <button
                    aria-selected={isActive}
                    className={`command-palette-item ${isActive ? "active" : ""}`}
                    id={`command-container-${container.id}`}
                    key={container.id}
                    onClick={() => selectCommandContainer(container.id)}
                    onMouseEnter={() => setActiveCommandIndex(index)}
                    role="option"
                    type="button"
                  >
                    <span className={`status-dot ${isRunning ? "running" : "stopped"}`} />
                    <span className="command-palette-copy">
                      <strong>{containerDisplayName(container)}</strong>
                      <span>{container.name === containerDisplayName(container) ? container.image : `${container.name} · ${container.image}`}</span>
                    </span>
                    <span className={`badge ${isRunning ? "" : "stopped"}`}>{container.state}</span>
                    {isCurrent ? <span className="command-palette-current">current</span> : <span className="command-palette-current">CPU {stats ? `${stats.cpu_percent.toFixed(1)}%` : "--"}</span>}
                  </button>
                );
              })}
            </div>

            <div className="command-palette-hints">
              <span>Up/Down to move</span>
              <span>Enter to select</span>
              <span>Esc to close</span>
            </div>
          </section>
        </div>
      ) : null}

      <section className="dozzle-layout" style={{ "--sidebar-width": `${sidebarWidth}px` } as CSSProperties}>
        <aside className={`dozzle-sidebar panel ${isMobileSidebarOpen ? "mobile-open" : ""}`}>
          <div className="sidebar-toolbar">
            <div className="sidebar-brand">
              <img alt="" className="brand-logo" src="/favicon.svg" />
              <div>
                <p className="dozzle-title">Docklight</p>
                <strong>Containers</strong>
              </div>
            </div>
            {selectedContainer ? (
              <button
                className={iconTooltip("Home", "page-button home-button sidebar-home-button")}
                onClick={showHomeView}
                aria-label="Home"
                data-tooltip="Home"
                title="Home"
                type="button"
              >
                <Icon name="home" />
              </button>
            ) : null}
            <label className="search sidebar-search">
              <span className="search-label">Search containers</span>
              <input
                ref={searchInputRef}
                type="search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="name, image, state, id"
                aria-label="Search containers"
              />
            </label>
            <button
              className={iconTooltip("Refresh containers", "refresh")}
              onClick={() => void loadContainers()}
              disabled={loadingContainers}
              aria-label="Refresh containers"
              data-tooltip="Refresh containers"
              title="Refresh containers"
              type="button"
            >
              <Icon name="refresh" />
            </button>
          </div>

          <div className="container-list" role="list">
            {filteredContainers.length === 0 && !loadingContainers ? (
              <div className="empty">No containers matched the current search.</div>
            ) : null}

            {groupedContainers.map((group) => {
              const groupIsActive = group.containers.some((container) => container.id === selectedContainer?.id);
              const isCollapsed = normalizedSearch ? false : collapsedGroups[group.key] ?? false;

              return (
                <section className={`service-group ${groupIsActive ? "active" : ""} ${isCollapsed ? "collapsed" : ""}`} key={group.key}>
                  <div className="service-group-header">
                    <button
                      aria-expanded={!isCollapsed}
                      aria-label={`${isCollapsed ? "Expand" : "Collapse"} ${group.name}`}
                      className={iconTooltip(`${isCollapsed ? "Expand" : "Collapse"} ${group.name}`, "group-collapse-button")}
                      data-tooltip={isCollapsed ? "Expand group" : "Collapse group"}
                      onClick={() => toggleComposeGroup(group.key)}
                      title={isCollapsed ? "Expand group" : "Collapse group"}
                      type="button"
                    >
                      <Icon name="chevron" />
                    </button>
                    <div>
                      <strong>{group.name}</strong>
                      <p className="meta">
                        {group.detail} · {group.serviceCount} service{group.serviceCount === 1 ? "" : "s"} · {group.containers.length} container{group.containers.length === 1 ? "" : "s"}
                      </p>
                    </div>
                    <span className={`badge ${group.runningCount > 0 ? "" : "stopped"}`}>
                      {group.runningCount}/{group.containers.length} running
                    </span>
                  </div>

                  <div className="service-group-body">
                    <div className="service-group-items">
                      {group.containers.map((container) => {
                    const isRunning = container.state === "running";
                    const isSelected = selectedContainer?.id === container.id;
                    const visiblePorts = formatPorts(container.ports).slice(0, 3);
                    const stats = statsByContainer[container.id];

                        return (
                      <article
                        key={container.id}
                        className={`container-item ${isSelected ? "selected" : ""}`}
                        role="button"
                        tabIndex={isCollapsed ? -1 : 0}
                        onClick={() => selectContainer(container.id)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault();
                            selectContainer(container.id);
                          }
                        }}
                      >
                        <div className="container-item-header">
                          <span className="container-name">
                            <span className={`status-dot ${isRunning ? "running" : "stopped"}`} />
                            <strong>{containerDisplayName(container)}</strong>
                          </span>
                          <span className={`badge ${isRunning ? "" : "stopped"}`}>{container.state}</span>
                        </div>
                        <p className="meta">{container.name === containerDisplayName(container) ? container.image : `${container.name} · ${container.image}`}</p>

                        <div className="metric-row">
                          <span>CPU {stats ? `${stats.cpu_percent.toFixed(1)}%` : "--"}</span>
                          <span>MEM {stats ? `${stats.memory_percent.toFixed(1)}%` : "--"}</span>
                          <span>{stats ? `${formatBytes(stats.memory_usage)} / ${formatBytes(stats.memory_limit)}` : container.status}</span>
                        </div>

                        {container.ports.length > 0 ? (
                          <div className="ports compact">
                            {visiblePorts.map((port) => (
                              <span className="port-chip" key={`${container.id}-${port}`}>
                                {port}
                              </span>
                            ))}
                          </div>
                        ) : (
                          <p className="meta">No published ports</p>
                        )}

                        <div className="actions inline-actions">
                          <button
                            className={iconTooltip(`Start ${container.name}`, "action start")}
                            disabled={isRunning || busyAction !== null}
                            onClick={(event) => {
                              event.stopPropagation();
                              void runAction(container, "start");
                            }}
                            aria-label={`Start ${container.name}`}
                            data-tooltip="Start"
                            title="Start"
                            type="button"
                          >
                            <Icon name="play" />
                          </button>
                          <button
                            className={iconTooltip(`Stop ${container.name}`, "action stop")}
                            disabled={!isRunning || busyAction !== null}
                            onClick={(event) => {
                              event.stopPropagation();
                              void runAction(container, "stop");
                            }}
                            aria-label={`Stop ${container.name}`}
                            data-tooltip="Stop"
                            title="Stop"
                            type="button"
                          >
                            <Icon name="stop" />
                          </button>
                          <button
                            className={iconTooltip(`Restart ${container.name}`, "action restart")}
                            disabled={!isRunning || busyAction !== null}
                            onClick={(event) => {
                              event.stopPropagation();
                              void runAction(container, "restart");
                            }}
                            aria-label={`Restart ${container.name}`}
                            data-tooltip="Restart"
                            title="Restart"
                            type="button"
                          >
                            <Icon name="restart" />
                          </button>
                          <button
                            className={iconTooltip(`Pull latest image for ${container.name}`, "action pull")}
                            disabled={busyAction !== null}
                            onClick={(event) => {
                              event.stopPropagation();
                              void runAction(container, "pull-latest");
                            }}
                            aria-label={`Pull latest image for ${container.name}`}
                            data-tooltip="Pull latest image"
                            title="Pull latest"
                            type="button"
                          >
                            <Icon name="pull" />
                          </button>
                          <button
                            className={iconTooltip(`Rebuild ${container.name}`, "action rebuild")}
                            disabled={busyAction !== null}
                            onClick={(event) => {
                              event.stopPropagation();
                              void runAction(container, "rebuild");
                            }}
                            aria-label={`Rebuild ${container.name}`}
                            data-tooltip="Rebuild"
                            title="Rebuild"
                            type="button"
                          >
                            <Icon name="rebuild" />
                          </button>
                          <button
                            className={iconTooltip(`Delete ${container.name}`, "action delete")}
                            disabled={busyAction !== null}
                            onClick={(event) => {
                              event.stopPropagation();
                              if (window.confirm(`Delete container ${container.name}? This force-removes the container.`)) {
                                void runAction(container, "delete");
                              }
                            }}
                            aria-label={`Delete ${container.name}`}
                            data-tooltip="Delete container"
                            title="Delete"
                            type="button"
                          >
                            <Icon name="delete" />
                          </button>
                        </div>
                      </article>
                        );
                      })}
                    </div>
                  </div>
                </section>
              );
            })}
          </div>
        </aside>
        <div
          aria-label="Resize container list"
          className="sidebar-resizer"
          onPointerDown={startSidebarResize}
          role="separator"
        />

        <section className="dozzle-logs panel">
          <header className="dozzle-header">
            <h1>{selectedContainer ? "Container Logs" : "Container CPU"}</h1>
            <div className="toolbar-meta header-meta">
              <button
                className={iconTooltip(isMobileSidebarOpen ? "Close containers" : "Open containers", "page-button mobile-sidebar-toggle")}
                onClick={() => setIsMobileSidebarOpen((current) => !current)}
                aria-label={isMobileSidebarOpen ? "Close containers" : "Open containers"}
                data-tooltip={isMobileSidebarOpen ? "Close containers" : "Open containers"}
                title={isMobileSidebarOpen ? "Close containers" : "Open containers"}
                type="button"
              >
                <Icon name="menu" />
              </button>
              <span className="host-chip">local docker</span>
              <span>{groupedContainers.length} groups</span>
              <span>{filteredContainers.length} containers</span>
              <span>{runningContainerCount} running</span>
              <span>{lastContainersUpdate ? `Updated ${lastContainersUpdate}` : "Waiting for data"}</span>
            </div>
          </header>

          {error ? <div className="error">{error}</div> : null}
          {notice ? <div className="notice">{notice}</div> : null}

          {!selectedContainer ? (
            <section className="resource-table-shell load-resource-table" aria-label="Container CPU usage">
              <div className="resource-table-header">
                <div>
                  <h2>Live usage</h2>
                  <p className="meta">All local containers</p>
                </div>
                <div className="resource-table-controls">
                  <div className="segmented-control" aria-label="Sort resource table by">
                    <button className={resourceSortMetric === "cpu" ? "active" : ""} onClick={() => setResourceSortMetric("cpu")} type="button">
                      CPU
                    </button>
                    <button className={resourceSortMetric === "memory" ? "active" : ""} onClick={() => setResourceSortMetric("memory")} type="button">
                      Memory
                    </button>
                  </div>
                  <div className="segmented-control" aria-label="Sort resource table direction">
                    <button className={resourceSortDirection === "desc" ? "active" : ""} onClick={() => setResourceSortDirection("desc")} type="button">
                      Desc
                    </button>
                    <button className={resourceSortDirection === "asc" ? "active" : ""} onClick={() => setResourceSortDirection("asc")} type="button">
                      Asc
                    </button>
                  </div>
                  <span className="host-chip">{runningContainerCount} running</span>
                </div>
              </div>

              <div className="resource-table-scroll">
                <table className="resource-table">
                  <thead>
                    <tr>
                      <th scope="col">Container</th>
                      <th scope="col">
                        <button
                          className={`table-sort-button ${resourceSortMetric === "cpu" ? "active" : ""}`}
                          onClick={() => {
                            setResourceSortDirection((current) => nextSortDirection(resourceSortMetric, "cpu", current));
                            setResourceSortMetric("cpu");
                          }}
                          type="button"
                        >
                          CPU
                          <span>{resourceSortMetric === "cpu" ? (resourceSortDirection === "desc" ? "↓" : "↑") : "↕"}</span>
                        </button>
                      </th>
                      <th scope="col">
                        <button
                          className={`table-sort-button ${resourceSortMetric === "memory" ? "active" : ""}`}
                          onClick={() => {
                            setResourceSortDirection((current) => nextSortDirection(resourceSortMetric, "memory", current));
                            setResourceSortMetric("memory");
                          }}
                          type="button"
                        >
                          Memory
                          <span>{resourceSortMetric === "memory" ? (resourceSortDirection === "desc" ? "↓" : "↑") : "↕"}</span>
                        </button>
                      </th>
                      <th scope="col">State</th>
                    </tr>
                  </thead>
                  <tbody>
                    {resourceRows.map((container) => {
                      const stats = statsByContainer[container.id];
                      const isRunning = container.state === "running";
                      const cpuPercent = stats?.cpu_percent;
                      const cpuBarWidth = Math.min(100, Math.max(0, cpuPercent ?? 0));

                      return (
                        <tr
                          key={`resource-${container.id}`}
                          onClick={() => selectContainer(container.id)}
                        >
                          <td>
                            <span className="resource-name">
                              <span className={`status-dot ${isRunning ? "running" : "stopped"}`} />
                              <span>
                                <strong>{containerDisplayName(container)}</strong>
                                <small>{container.name}</small>
                              </span>
                            </span>
                          </td>
                          <td>
                            <span className="cpu-meter">
                              <span className="cpu-track" aria-hidden="true">
                                <span style={{ width: `${cpuBarWidth}%` }} />
                              </span>
                              <strong>{isRunning ? formatCpuPercent(cpuPercent) : "--"}</strong>
                            </span>
                          </td>
                          <td>{stats ? `${stats.memory_percent.toFixed(1)}%` : "--"}</td>
                          <td>
                            <span className={`badge ${isRunning ? "" : "stopped"}`}>{container.state}</span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>
          ) : null}

          {selectedContainer ? (
            <>
              <section className="selected-container-summary" aria-label={`${selectedContainer.name} stats and actions`}>
                <div className="selected-container-identity">
                  <span className={`status-dot ${selectedContainer.state === "running" ? "running" : "stopped"}`} />
                  <div>
                    <h2>{selectedContainer.name}</h2>
                    <p className="meta">
                      {selectedContainer.image} · {selectedContainer.id.slice(0, 12)}
                    </p>
                    <p className="meta">{selectedContainer.status}</p>
                  </div>
                </div>

                <div className="selected-stats-grid">
                  <div className="selected-stat">
                    <span>CPU</span>
                    <strong>{selectedContainer.state === "running" ? formatCpuPercent(selectedStats?.cpu_percent) : "--"}</strong>
                  </div>
                  <div className="selected-stat">
                    <span>Memory</span>
                    <strong>{selectedStats ? `${selectedStats.memory_percent.toFixed(1)}%` : "--"}</strong>
                    <small>{selectedStats ? `${formatBytes(selectedStats.memory_usage)} / ${formatBytes(selectedStats.memory_limit)}` : "No live stats"}</small>
                  </div>
                  <div className="selected-stat">
                    <span>Network</span>
                    <strong>{selectedStats ? `${formatBytes(selectedStats.network_rx)} ↓` : "--"}</strong>
                    <small>{selectedStats ? `${formatBytes(selectedStats.network_tx)} ↑` : "No live stats"}</small>
                  </div>
                  <div className="selected-stat">
                    <span>Disk I/O</span>
                    <strong>{selectedStats ? `${formatBytes(selectedStats.block_read)} read` : "--"}</strong>
                    <small>{selectedStats ? `${formatBytes(selectedStats.block_write)} write` : "No live stats"}</small>
                  </div>
                </div>

                <div className="actions selected-actions">
                  <button
                    className={iconTooltip(`Start ${selectedContainer.name}`, "action start")}
                    disabled={selectedContainer.state === "running" || busyAction !== null}
                    onClick={() => void runAction(selectedContainer, "start")}
                    aria-label={`Start ${selectedContainer.name}`}
                    data-tooltip="Start"
                    title="Start"
                    type="button"
                  >
                    <Icon name="play" />
                  </button>
                  <button
                    className={iconTooltip(`Stop ${selectedContainer.name}`, "action stop")}
                    disabled={selectedContainer.state !== "running" || busyAction !== null}
                    onClick={() => void runAction(selectedContainer, "stop")}
                    aria-label={`Stop ${selectedContainer.name}`}
                    data-tooltip="Stop"
                    title="Stop"
                    type="button"
                  >
                    <Icon name="stop" />
                  </button>
                  <button
                    className={iconTooltip(`Restart ${selectedContainer.name}`, "action restart")}
                    disabled={selectedContainer.state !== "running" || busyAction !== null}
                    onClick={() => void runAction(selectedContainer, "restart")}
                    aria-label={`Restart ${selectedContainer.name}`}
                    data-tooltip="Restart"
                    title="Restart"
                    type="button"
                  >
                    <Icon name="restart" />
                  </button>
                  <button
                    className={iconTooltip(`Pull latest image for ${selectedContainer.name}`, "action pull")}
                    disabled={busyAction !== null}
                    onClick={() => void runAction(selectedContainer, "pull-latest")}
                    aria-label={`Pull latest image for ${selectedContainer.name}`}
                    data-tooltip="Pull latest image"
                    title="Pull latest"
                    type="button"
                  >
                    <Icon name="pull" />
                  </button>
                  <button
                    className={iconTooltip(`Rebuild ${selectedContainer.name}`, "action rebuild")}
                    disabled={busyAction !== null}
                    onClick={() => void runAction(selectedContainer, "rebuild")}
                    aria-label={`Rebuild ${selectedContainer.name}`}
                    data-tooltip="Rebuild"
                    title="Rebuild"
                    type="button"
                  >
                    <Icon name="rebuild" />
                  </button>
                  <button
                    className={iconTooltip(`Delete ${selectedContainer.name}`, "action delete")}
                    disabled={busyAction !== null}
                    onClick={() => {
                      if (window.confirm(`Delete container ${selectedContainer.name}? This force-removes the container.`)) {
                        void runAction(selectedContainer, "delete");
                      }
                    }}
                    aria-label={`Delete ${selectedContainer.name}`}
                    data-tooltip="Delete container"
                    title="Delete"
                    type="button"
                  >
                    <Icon name="delete" />
                  </button>
                </div>
              </section>

              <div className="logs-toolbar">
                <div className="logs-title">
                  <h2>Logs</h2>
                  <p className="meta">Live stream for {selectedContainer.name}</p>
                </div>

                <div className="toolbar-actions logs-actions">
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

                  <label className="search tail-input">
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

                  <button
                    className="page-button"
                    onClick={() => setAutoScroll((value) => !value)}
                    aria-pressed={autoScroll}
                    type="button"
                  >
                    {autoScroll ? "Auto-scroll on" : "Auto-scroll off"}
                  </button>

                  <button
                    className="page-button"
                    onClick={() => setHighlightLogs((value) => !value)}
                    aria-pressed={highlightLogs}
                    type="button"
                  >
                    {highlightLogs ? "Color logs on" : "Color logs off"}
                  </button>

                  <button
                    className={iconTooltip("Refresh logs", "refresh")}
                    onClick={() => setLogStreamRestartKey((value) => value + 1)}
                    disabled={loadingLogs}
                    aria-label="Refresh logs"
                    data-tooltip="Refresh logs"
                    title="Refresh logs"
                    type="button"
                  >
                    <Icon name="refresh" />
                  </button>

                  <a
                    className={iconTooltip("Open logs page", "page-button")}
                    href={appPath(`/containers/${selectedContainer.id}/logs?name=${encodeURIComponent(selectedContainer.name)}`)}
                    aria-label="Open logs page"
                    data-tooltip="Open logs page"
                    title="Open logs page"
                  >
                    <Icon name="logs" />
                  </a>
                </div>
              </div>

              <div className="toolbar-meta logs-meta">
                <span>{lastLogsUpdate ? `Updated ${lastLogsUpdate}` : "Waiting for logs"}</span>
                {logFilter ? <span>{visibleLogs.split("\n").filter(Boolean).length} matching lines</span> : null}
              </div>

              <div className="logs-pane">
                {logsError ? <div className="error">{logsError}</div> : null}
                {!logsError && !visibleLogs ? <div className="empty">No logs matched this view.</div> : null}

                <div ref={logsShellRef} className="logs-shell dozzle-logs-shell">
                  <div className="terminal-bar" aria-hidden="true">
                    <span />
                    <span />
                    <span />
                  </div>
                  <pre className={`logs-output ${highlightLogs ? "highlighted" : ""}`}>
                    {visibleLogLines.map((line, index) => (
                      <span className={`log-line ${highlightLogs ? classifyLogLine(line) : "default"}`} key={`${index}-${line}`}>
                        {line || " "}
                        {"\n"}
                      </span>
                    ))}
                  </pre>
                </div>
              </div>
            </>
          ) : null}
        </section>
      </section>
      <ViewportTooltip tooltip={tooltip} />
    </main>
  );
}
