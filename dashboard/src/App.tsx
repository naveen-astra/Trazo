import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, Outlet, useLocation, useNavigate } from "react-router-dom";

import BrandMark from "./components/Brand";
import { Select } from "./components/Controls";
import {
  IconAgents,
  IconAlert,
  IconLogs,
  IconMenu,
  IconModel,
  IconMoon,
  IconOverview,
  IconPlay,
  IconRuns,
  IconSearch,
  IconSettings,
  IconShield,
  IconSignOut,
  IconSun,
  IconTraces,
  IconWrench,
} from "./components/Icons";
import { useDetectionsFeed, useProjects } from "./hooks/useCatalog";
import { useLiveRefresh, type LiveEvent } from "./hooks/useLiveRefresh";
import { useAuth } from "./lib/auth";
import { detectionTitle } from "./lib/detectionTitle";
import { useFilters } from "./lib/filters";
import { usePreferences } from "./lib/preferences";

// Nav lists only surfaces this control plane actually serves. Sections a
// product like this often has but Trazo records no data for (datasets,
// evaluations, prompt diffs, alert rules, approvals, integrations) are
// deliberately absent rather than rendered as dead links.
const NAV = [
  {
    group: "Observe",
    items: [
      { to: "/", label: "Overview", icon: <IconOverview />, end: true },
      { to: "/runs", label: "Runs", icon: <IconRuns />, end: false },
      { to: "/traces", label: "Traces", icon: <IconTraces />, end: false },
      { to: "/agents", label: "Agents", icon: <IconAgents />, end: false },
      { to: "/tools", label: "Tools", icon: <IconWrench />, end: false },
      { to: "/models", label: "Models", icon: <IconModel />, end: false },
    ],
  },
  {
    group: "Debug",
    items: [
      { to: "/replay", label: "Replay Studio", icon: <IconPlay />, end: false },
      { to: "/logs", label: "Logs", icon: <IconLogs />, end: false },
    ],
  },
  {
    group: "Govern",
    items: [
      { to: "/incidents", label: "Incidents", icon: <IconAlert />, end: false },
      { to: "/policy", label: "Policy", icon: <IconShield />, end: false },
    ],
  },
];

/** The feed returns at most this many, so a full page is shown as "100+". */
const INCIDENTS_COUNTED = 100;

function NavItem({
  to,
  end = false,
  children,
}: {
  to: string;
  end?: boolean;
  children: ReactNode;
}) {
  const { pathname } = useLocation();
  // A run's replay lives under /runs, but belongs to Replay Studio.
  const here = /^\/runs\/[^/]+\/replay/.test(pathname) ? "/replay" : pathname;
  const active = here === to || (!end && here.startsWith(`${to}/`));
  return (
    <Link
      to={to}
      className={active ? "nav-item nav-item--active" : "nav-item"}
      aria-current={active ? "page" : undefined}
    >
      {children}
    </Link>
  );
}

/** Fires a desktop notification for the two event kinds worth
 * interrupting someone for, gated by Settings → Notifications. Lives
 * outside the component so its identity is stable across renders and it
 * has no reason to be a hook itself — it's a plain reaction to one value. */
function maybeNotify(
  event: LiveEvent,
  prefs: {
    desktopNotificationsEnabled: boolean;
    notifyOnCriticalDetection: boolean;
    notifyOnPolicyDenial: boolean;
  },
): void {
  if (!prefs.desktopNotificationsEnabled) return;
  if (typeof Notification === "undefined" || Notification.permission !== "granted") return;

  let title: string | null = null;
  let body = `Run ${event.run_id.slice(0, 18)}…`;

  if (
    event.kind === "detection.raised" &&
    prefs.notifyOnCriticalDetection &&
    event.payload.severity === "critical"
  ) {
    title = detectionTitle(String(event.payload.detector ?? ""));
  } else if (
    event.kind === "policy.decision" &&
    prefs.notifyOnPolicyDenial &&
    event.payload.decision === "deny"
  ) {
    title = "Policy denial";
    body = `${String(event.payload.policy_id ?? "a policy")} denied an action on this run`;
  }

  if (!title) return;

  const notification = new Notification(title, { body, tag: event.event_id });
  notification.onclick = () => {
    window.focus();
    window.location.assign(`/runs/${event.run_id}`);
  };
}

export default function App() {
  const { project, setProject } = useFilters();
  const preferences = usePreferences();
  const { authRequired, signOut } = useAuth();
  const { data: incidentFeed } = useDetectionsFeed({ project, limit: INCIDENTS_COUNTED });
  const { data: projectsPage } = useProjects();
  // One SSE subscription for the whole app: every list/aggregate view
  // re-reads the moment events land (see useLiveRefresh), and it also
  // drives desktop notifications below.
  const { connected, streaming, lastEvent } = useLiveRefresh(project, {
    enabled: preferences.liveUpdatesEnabled,
  });
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [query, setQuery] = useState("");
  const [navOpen, setNavOpen] = useState(false);
  const search = useRef<HTMLInputElement>(null);

  const incidents = incidentFeed?.detections.length ?? 0;
  const projects = projectsPage?.projects ?? [];

  const notifiedEventId = useRef<string | null>(null);
  useEffect(() => {
    if (!lastEvent || lastEvent.event_id === notifiedEventId.current) return;
    notifiedEventId.current = lastEvent.event_id;
    maybeNotify(lastEvent, preferences);
  }, [lastEvent, preferences]);

  useEffect(() => setNavOpen(false), [pathname]);

  // "/" jumps to the search box, unless something is being typed already.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setNavOpen(false);
      const target = event.target as HTMLElement;
      if (event.key !== "/" || target.closest("input, textarea, select")) return;
      event.preventDefault();
      search.current?.focus();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const nextTheme = preferences.resolvedTheme === "dark" ? "light" : "dark";
  const liveState = !preferences.liveUpdatesEnabled
    ? "Live updates off"
    : connected === null
      ? "Connecting"
      : !connected
        ? "Offline"
        : streaming
          ? "Receiving"
          : "Live";

  return (
    <div className={navOpen ? "app app--nav-open" : "app"}>
      <button
        type="button"
        className="sidebar__scrim"
        aria-label="Close menu"
        onClick={() => setNavOpen(false)}
      />
      <nav className="sidebar" aria-label="Main">
        <Link to="/" className="brand">
          <BrandMark /> Trazo
        </Link>

        {/* Not a workspace switcher: Trazo has no tenancy (ADR-009). It
            filters the calls that take a project; the catalogue pages
            (Traces, Agents, Tools, Models) always cover every project. */}
        <div className="sidebar__project">
          <Select
            label="Project"
            title="Filters Overview, Runs, Replay Studio, Incidents and Policy"
            value={project ?? ""}
            onChange={(value) => setProject(value || undefined)}
          >
            <option value="">All projects</option>
            {projects.map((entry) => (
              <option key={entry.project_id} value={entry.project_id}>
                {entry.name} ({entry.runs})
              </option>
            ))}
          </Select>
        </div>

        {NAV.map((section) => (
          <div key={section.group}>
            <div className="sidebar__group">{section.group}</div>
            {section.items.map((item) => (
              <NavItem key={item.to} to={item.to} end={item.end}>
                {item.icon}
                {item.label}
                {item.to === "/incidents" && incidents > 0 && (
                  <span className="nav-item__count">
                    {incidents === INCIDENTS_COUNTED ? `${incidents}+` : incidents}
                  </span>
                )}
              </NavItem>
            ))}
          </div>
        ))}

        <div className="sidebar__footer">
          <NavItem to="/settings">
            <IconSettings />
            Settings
          </NavItem>
          {authRequired && (
            <button type="button" className="nav-item" onClick={() => void signOut()}>
              <IconSignOut />
              Sign out
            </button>
          )}
        </div>
      </nav>

      <div className="main">
        <header className="topbar">
          <button
            type="button"
            className="button button--icon button--quiet topbar__menu"
            aria-label="Open menu"
            aria-expanded={navOpen}
            onClick={() => setNavOpen(true)}
          >
            <IconMenu size={18} />
          </button>
          <form
            className="topbar__search"
            onSubmit={(event) => {
              event.preventDefault();
              const trimmed = query.trim();
              if (trimmed) navigate(`/runs/${encodeURIComponent(trimmed)}`);
            }}
          >
            <IconSearch size={15} />
            <input
              ref={search}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Open a run by its id"
              aria-label="Open a run by its id"
            />
            <kbd>/</kbd>
          </form>

          <span
            className={`live-state${connected ? " live-state--connected" : ""}${streaming ? " live-state--on" : ""}`}
            title={
              connected
                ? "Connected: pages update as events arrive"
                : "Not connected: pages update when you open them"
            }
          >
            <span className="badge__dot" />
            <span className="live-state__text">{liveState}</span>
          </span>
          <button
            type="button"
            className="button button--icon button--quiet"
            aria-label={`Switch to the ${nextTheme} theme`}
            title={`Switch to the ${nextTheme} theme`}
            onClick={() => preferences.setTheme(nextTheme)}
          >
            {nextTheme === "light" ? <IconSun size={17} /> : <IconMoon size={17} />}
          </button>
        </header>
        <Outlet />
      </div>
    </div>
  );
}
