// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Comcon contributors
/**
 * Which origin the Comcon panel trusts: the dashboard it frames and the only
 * sender of the comcon:close / comcon:logout messages.
 *
 * The dashboard origin is the origin of /comcon/status dashboard_url (derived
 * from server_url), else https://comcon.run. A framed URL must have exactly
 * that origin and use https, except for a localhost dev server.
 * Import-free so ComfyUI can auto-load it and node --test can import it.
 */

export const DEFAULT_DASHBOARD_ORIGIN = "https://comcon.run";

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

function parse(url) {
    try {
        return new URL(url);
    } catch (_) {
        return null;
    }
}

export function dashboardOrigin(dashboardUrl) {
    const u = dashboardUrl ? parse(dashboardUrl) : null;
    return u ? u.origin : DEFAULT_DASHBOARD_ORIGIN;
}

export function isAllowedDashboardOrigin(origin, dashboardUrl) {
    if (!origin) return false;
    return origin === dashboardOrigin(dashboardUrl) || origin === DEFAULT_DASHBOARD_ORIGIN;
}

export function isAllowedDashboardFrameUrl(url, dashboardUrl) {
    const u = typeof url === "string" ? parse(url) : null;
    if (!u) return false;
    const secure = u.protocol === "https:" || (u.protocol === "http:" && LOCAL_HOSTS.has(u.hostname));
    return secure && isAllowedDashboardOrigin(u.origin, dashboardUrl);
}
