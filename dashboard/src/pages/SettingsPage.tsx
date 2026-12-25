import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { API_BASE_URL, getHealthz } from "../api/runApi";
import { SegmentedControl, Select } from "../components/Controls";
import { PageHead } from "../components/Page";
import { useProjects } from "../hooks/useCatalog";
import { useLiveRefresh } from "../hooks/useLiveRefresh";
import { useAuth } from "../lib/auth";
import { RANGE_OPTIONS, useFilters } from "../lib/filters";
import { NOT_RECORDED } from "../lib/format";
import { usePreferences, type Theme } from "../lib/preferences";

type Section = "appearance" | "defaults" | "notifications" | "security" | "application";

const SECTIONS: { id: Section; label: string }[] = [
  { id: "appearance", label: "Appearance" },
  { id: "defaults", label: "Defaults" },
  { id: "notifications", label: "Notifications" },
  { id: "security", label: "Access" },
  { id: "application", label: "Connection" },
];

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="card">
      <div className="card__head">
        <h2 className="card__title">{title}</h2>
      </div>
      {children}
    </section>
  );
}

function Setting({
  label,
  hint,
  nested = false,
  children,
}: {
  label: string;
  hint?: ReactNode;
  nested?: boolean;
  children?: ReactNode;
}) {
  return (
    <div className={nested ? "setting setting--nested" : "setting"}>
      <div className="setting__text">
        <div className="setting__label">{label}</div>
        {hint && <p className="setting__hint">{hint}</p>}
      </div>
      {children}
    </div>
  );
}

function Toggle({
  label,
  checked,
  disabled = false,
  onChange,
}: {
  label: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-label={label}
      aria-checked={checked}
      disabled={disabled}
      className={checked ? "toggle toggle--on" : "toggle"}
      onClick={() => onChange(!checked)}
    >
      <span className="toggle__thumb" />
    </button>
  );
}

// A theme's own colours, fixed on purpose: each preview has to look like the
// theme it stands for, whichever one is on screen.
const PREVIEW = {
  light: { page: "#fafafa", panel: "#ffffff", line: "#d0d0d0", ink: "#171717", soft: "#b8b8b8" },
  dark: { page: "#0d0d0e", panel: "#1e1e20", line: "#39393c", ink: "#ededed", soft: "#6c6c71" },
};

function Miniature({ theme }: { theme: "light" | "dark" }) {
  const { page, panel, line, ink, soft } = PREVIEW[theme];
  return (
    <>
      <rect width="132" height="84" fill={page} />
      <path d="M30.5 0v84" stroke={line} />
      <rect x="7" y="9" width="12" height="4" rx="2" fill={ink} />
      {[22, 31, 40].map((y) => (
        <rect key={y} x="7" y={y} width="16" height="3" rx="1.5" fill={soft} />
      ))}
      <rect x="38.5" y="9.5" width="85" height="65" rx="4" fill={panel} stroke={line} />
      <rect x="45" y="17" width="26" height="4" rx="2" fill={ink} />
      {[34, 26, 40, 30, 44, 36, 48].map((height, i) => (
        <rect
          key={i}
          x={46 + i * 10.5}
          y={68 - height * 0.8}
          width="7"
          height={height * 0.8}
          rx="1.5"
          fill={i === 5 ? ink : soft}
        />
      ))}
    </>
  );
}

const THEMES: { value: Theme; label: string }[] = [
  { value: "system", label: "System" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

function ThemeChoice() {
  const { theme, setTheme } = usePreferences();
  return (
    <div className="theme-choices" role="radiogroup" aria-label="Theme">
      {THEMES.map(({ value, label }) => (
        <button
          key={value}
          type="button"
          role="radio"
          aria-checked={theme === value}
          className="theme-choice"
          onClick={() => setTheme(value)}
        >
          <svg viewBox="0 0 132 84" aria-hidden>
            <Miniature theme={value === "dark" ? "dark" : "light"} />
            {value === "system" && (
              <>
                <clipPath id="dark-half">
                  <path d="M80 0h52v84H52z" />
                </clipPath>
                <g clipPath="url(#dark-half)">
                  <Miniature theme="dark" />
                </g>
              </>
            )}
          </svg>
          {label}
        </button>
      ))}
    </div>
  );
}

function AppearanceSection() {
  const { density, setDensity } = usePreferences();
  return (
    <Panel title="Appearance">
      <Setting label="Theme" hint="System follows your computer's setting.">
        <ThemeChoice />
      </Setting>
      <Setting label="Table rows" hint="Compact fits more rows on the screen.">
        <SegmentedControl
          label="Table rows"
          value={density}
          onChange={setDensity}
          options={[
            { value: "comfortable", label: "Comfortable" },
            { value: "compact", label: "Compact" },
          ]}
        />
      </Setting>
    </Panel>
  );
}

function DefaultsSection() {
  const {
    defaultProject,
    setDefaultProject,
    defaultRangeLabel,
    setDefaultRangeLabel,
    liveUpdatesEnabled,
    setLiveUpdatesEnabled,
  } = usePreferences();
  const { data: projectsPage } = useProjects();
  return (
    <Panel title="Defaults">
      <Setting label="Project" hint="The project shown when the dashboard opens.">
        <Select
          label="Default project"
          value={defaultProject ?? ""}
          onChange={(value) => setDefaultProject(value || undefined)}
        >
          <option value="">All projects</option>
          {(projectsPage?.projects ?? []).map((entry) => (
            <option key={entry.project_id} value={entry.project_id}>
              {entry.name}
            </option>
          ))}
        </Select>
      </Setting>
      <Setting label="Period" hint="How far back the Overview looks when it opens.">
        <Select label="Default period" value={defaultRangeLabel} onChange={setDefaultRangeLabel}>
          {RANGE_OPTIONS.map((option) => (
            <option key={option.label} value={option.label}>
              {option.label}
            </option>
          ))}
        </Select>
      </Setting>
      <Setting
        label="Live updates"
        hint="Pages update as events arrive. When off, they update only when you move between pages."
      >
        <Toggle
          label="Live updates"
          checked={liveUpdatesEnabled}
          onChange={setLiveUpdatesEnabled}
        />
      </Setting>
    </Panel>
  );
}

function NotificationsSection() {
  const {
    desktopNotificationsEnabled,
    setDesktopNotificationsEnabled,
    notifyOnCriticalDetection,
    setNotifyOnCriticalDetection,
    notifyOnPolicyDenial,
    setNotifyOnPolicyDenial,
  } = usePreferences();
  const [permissionDenied, setPermissionDenied] = useState(false);
  const supported = typeof Notification !== "undefined";

  async function handleToggle(next: boolean) {
    const granted = next && (await Notification.requestPermission()) === "granted";
    setPermissionDenied(next && !granted);
    setDesktopNotificationsEnabled(granted);
  }

  return (
    <Panel title="Notifications">
      <Setting
        label="Desktop notifications"
        hint={
          !supported ? (
            "This browser does not support desktop notifications."
          ) : permissionDenied ? (
            <span className="critical">
              The browser blocked notifications. Allow them for this site in the browser&apos;s
              settings, then try again.
            </span>
          ) : (
            "Shown by your computer while the dashboard is open."
          )
        }
      >
        <Toggle
          label="Desktop notifications"
          checked={desktopNotificationsEnabled}
          disabled={!supported}
          onChange={(checked) => void handleToggle(checked)}
        />
      </Setting>
      <Setting label="Critical incidents" nested>
        <Toggle
          label="Notify about critical incidents"
          checked={notifyOnCriticalDetection}
          disabled={!desktopNotificationsEnabled}
          onChange={setNotifyOnCriticalDetection}
        />
      </Setting>
      <Setting label="Policy denials" nested>
        <Toggle
          label="Notify about policy denials"
          checked={notifyOnPolicyDenial}
          disabled={!desktopNotificationsEnabled}
          onChange={setNotifyOnPolicyDenial}
        />
      </Setting>
    </Panel>
  );
}

function AccessSection() {
  const { authRequired, signOut } = useAuth();
  return (
    <Panel title="Access">
      <Setting
        label={authRequired ? "Password required" : "No password set"}
        hint={
          authRequired
            ? "A session lasts 12 hours by default. It also ends when you sign out or the password changes."
            : "Anyone who can reach this address can read its runs. Keep it on your own computer or a private network."
        }
      >
        {authRequired && (
          <button type="button" className="button" onClick={() => void signOut()}>
            Sign out
          </button>
        )}
      </Setting>
      <ul className="settings-list">
        <li>The dashboard can only read. Signing in never allows sending or changing events.</li>
        <li>
          Sending events and checking policy need the server&apos;s API key (
          <code className="mono">TRAZO_API_KEY</code>). The SDK and command line read with the same
          key.
        </li>
        <li>Everyone shares one password. There are no separate accounts or teams.</li>
      </ul>
    </Panel>
  );
}

function ConnectionSection() {
  const { project } = useFilters();
  const { liveUpdatesEnabled } = usePreferences();
  const { connected } = useLiveRefresh(project, { enabled: liveUpdatesEnabled });
  const { data: healthz } = useQuery({
    queryKey: ["healthz"],
    queryFn: getHealthz,
    staleTime: 60_000,
  });

  const stream = !liveUpdatesEnabled
    ? "Off, in Defaults"
    : connected === null
      ? "Connecting"
      : connected
        ? "Connected"
        : "Disconnected";
  return (
    <Panel title="Connection">
      <div className="card__body">
        <dl className="kv">
          <dt>Control plane</dt>
          <dd className="mono">{API_BASE_URL || window.location.origin}</dd>
          <dt>Version</dt>
          <dd>{healthz?.version ?? NOT_RECORDED}</dd>
          <dt>Live updates</dt>
          <dd className={connected === false ? "critical" : undefined}>{stream}</dd>
        </dl>
        <p className="page__note" style={{ marginTop: 10 }}>
          Pages update when the server announces a new event. If the connection drops, they keep
          showing the last data received.
        </p>
      </div>
    </Panel>
  );
}

export default function SettingsPage() {
  const [active, setActive] = useState<Section>("appearance");

  return (
    <div className="page">
      <PageHead title="Settings" sub="Kept in this browser." />
      <div className="settings-layout">
        <nav className="settings-nav" aria-label="Settings sections">
          {SECTIONS.map((section) => (
            <button
              key={section.id}
              type="button"
              className={active === section.id ? "nav-item nav-item--active" : "nav-item"}
              aria-current={active === section.id ? "true" : undefined}
              onClick={() => setActive(section.id)}
            >
              {section.label}
            </button>
          ))}
        </nav>
        {active === "appearance" && <AppearanceSection />}
        {active === "defaults" && <DefaultsSection />}
        {active === "notifications" && <NotificationsSection />}
        {active === "security" && <AccessSection />}
        {active === "application" && <ConnectionSection />}
      </div>
    </div>
  );
}
