import React from "react";
import { createRoot } from "react-dom/client";
import { FleetDashboard } from "./fleet-dashboard";
import "../app/globals.css";

function App() {
  return <FleetDashboard />;
}

createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
