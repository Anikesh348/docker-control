const configuredBasePath = (import.meta.env.VITE_BASE_PATH || "").trim();
export const APP_BASE_PATH = configuredBasePath
  ? `/${configuredBasePath.replace(/^\/+|\/+$/g, "")}`
  : "";

export const apiPath = (path: string) => `${APP_BASE_PATH}${path}`;
export const appPath = (path: string) => `${APP_BASE_PATH}${path}`;

export const stripAppBasePath = (path: string) =>
  APP_BASE_PATH && path.startsWith(APP_BASE_PATH)
    ? path.slice(APP_BASE_PATH.length) || "/"
    : path;
