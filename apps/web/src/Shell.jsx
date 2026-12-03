import { useContext, useEffect, useState } from "react";
import { SessionContext, ThemeContext } from "./contexts";
import { Icon } from "./ui";
import { useFocusMode } from "./game";
import "./game.css";
import "./shell.css";

const SIDEBAR_COLLAPSED_KEY = "prepaired.sidebarCollapsed";

const NAV = [
  { id: "dashboard", label: "Dashboard", icon: "home" },
  { id: "topics", label: "Practice", icon: "play" },
  { id: "weakness", label: "Weakness Map", icon: "target" },
  { id: "analytics", label: "Progress", icon: "chart" },
  { id: "bookmarks", label: "Bookmarks", icon: "bookmark" },
];

const RESOURCE_NAV = [
  { id: "who-its-for", label: "Who it's for", icon: "user" },
  { id: "faq", label: "FAQ", icon: "info" },
];

function initials(name = "") {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] || "C") + (parts[1]?.[0] || "")).toUpperCase();
}

function ThemeButton() {
  const { theme, setTheme } = useContext(ThemeContext);
  return (
    <button
      type="button"
      className="icon-btn"
      onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
      aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
      title={theme === "dark" ? "Light theme" : "Dark theme"}
    >
      <Icon name={theme === "dark" ? "sun" : "moon"} size={16} />
    </button>
  );
}

/** Focus mode: hides levels, skill map, combos and session summaries (display only). */
function FocusButton() {
  const [focus, setFocus] = useFocusMode();
  return (
    <button
      type="button"
      className={`icon-btn${focus ? " focus-on" : ""}`}
      onClick={() => setFocus(!focus)}
      aria-pressed={focus}
      aria-label={focus ? "Focus mode on: show game elements" : "Focus mode off: hide game elements"}
      title={focus ? "Focus mode on (game elements hidden)" : "Focus mode: hide game elements"}
    >
      <Icon name="gamepad" size={16} />
    </button>
  );
}

/**
 * Shared authenticated layout: sidebar on desktop, bottom tab bar on small screens.
 * `title`/`subtitle`/`actions` render the page header.
 */
export default function Shell({ page, navigate, title, subtitle, actions, children }) {
  const { candidate, signOut } = useContext(SessionContext);
  const [focus] = useFocusMode();
  const nav = focus ? NAV : [...NAV, { id: "achievements", label: "Achievements", icon: "trophy" }];
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === "1"; } catch { return false; }
  });

  useEffect(() => {
    try { localStorage.setItem(SIDEBAR_COLLAPSED_KEY, collapsed ? "1" : "0"); } catch { /* ignore */ }
  }, [collapsed]);

  const renderNavItem = (it) => (
    <button
      key={it.id}
      type="button"
      className="nav-item"
      aria-current={page === it.id ? "page" : undefined}
      aria-label={collapsed ? it.label : undefined}
      title={collapsed ? it.label : undefined}
      onClick={() => navigate(it.id)}
    >
      <Icon name={it.icon} size={18} />
      {!collapsed && <span>{it.label}</span>}
    </button>
  );

  return (
    <div className="shell page">
      <nav className={`side-nav${collapsed ? " collapsed" : ""}`} aria-label="Main navigation">
        <button
          type="button"
          className="sidebar-toggle"
          onClick={() => setCollapsed((c) => !c)}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
        >
          <span className={`toggle-arrow${collapsed ? "" : " is-open"}`}><Icon name="arrow" size={13} /></span>
        </button>
        <div className="side-brand brand-identity">
          <span className="brand-mark" aria-hidden="true"><img className="brand-mark-img" src="/prepaired-logo.png" alt="" /></span>
          {!collapsed && <span className="brand-word">Prep<span className="brand-ai">AI</span>red</span>}
        </div>
        {!collapsed && <div className="nav-label">Workspace</div>}
        {nav.map(renderNavItem)}
        {!collapsed && <div className="nav-label">Resources</div>}
        {RESOURCE_NAV.map(renderNavItem)}
        {candidate?.is_admin && (
          <>
            {!collapsed && <div className="nav-label">Admin</div>}
            {renderNavItem({ id: "admin", label: "Admin", icon: "user" })}
          </>
        )}
        <div className="nav-spacer" />
        <div className="side-user">
          <span className="avatar" aria-hidden="true">{initials(candidate?.name)}</span>
          {!collapsed && (
            <>
              <div className="side-user-meta">
                <div className="side-user-name">{candidate?.name?.trim() || "Candidate"}</div>
                <div className="side-user-sub">{candidate?.email || candidate?.college || ""}</div>
              </div>
              <FocusButton />
              <ThemeButton />
              <button type="button" className="icon-btn" onClick={signOut} aria-label="Sign out" title="Sign out">
                <Icon name="logout" size={16} />
              </button>
            </>
          )}
        </div>
      </nav>

      <div className="shell-main">
        <div className="mobile-top">
          <span className="brand-identity">
            <span className="brand-mark" aria-hidden="true"><img className="brand-mark-img" src="/prepaired-logo.png" alt="" /></span>
            <span className="brand-word">Prep<span className="brand-ai">AI</span>red</span>
          </span>
          <span className="row">
            <FocusButton />
            <ThemeButton />
            <button type="button" className="icon-btn" onClick={signOut} aria-label="Sign out"><Icon name="logout" size={16} /></button>
          </span>
        </div>
        <header className="shell-header">
          <div>
            <h1>{title}</h1>
            {subtitle && <p className="sub">{subtitle}</p>}
          </div>
          {actions && <div className="shell-actions">{actions}</div>}
        </header>
        <main className="shell-content">{children}</main>
      </div>
    </div>
  );
}
