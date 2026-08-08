import React from "react";
import { createRoot } from "react-dom/client";
import { ContainerDashboard } from "../components/container-dashboard";
import { ContainerLogsPage } from "./container-logs-page";
import { stripAppBasePath } from "./paths";
import "../app/globals.css";

function App() {
  const logsMatch = /^\/containers\/([^/]+)\/logs\/?$/.exec(
    stripAppBasePath(window.location.pathname)
  );

  if (logsMatch) {
    return <ContainerLogsPage containerId={decodeURIComponent(logsMatch[1])} />;
  }

  return <ContainerDashboard />;
}

createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
