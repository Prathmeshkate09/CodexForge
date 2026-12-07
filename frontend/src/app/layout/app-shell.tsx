import { Link, Outlet, useLocation } from "react-router-dom";

import { useAuth } from "../../features/auth/auth-context";
import { BrandMarkIcon, MoonIcon, SunIcon } from "../../shared/ui/icons";
import { useThemePreference } from "../../shared/ui/theme";

export function AppShell() {
  const location = useLocation();
  const auth = useAuth();
  const { resolvedTheme, toggleTheme } = useThemePreference();
  const isDashboard = location.pathname === "/";
  const runPathId = location.pathname.startsWith("/runs/")
    ? location.pathname.slice("/runs/".length).slice(0, 8)
    : null;
  const accountLabel = auth.user?.displayName ?? auth.user?.email ?? "Signed in";
  const accountInitial = accountLabel.trim().charAt(0).toUpperCase() || "U";
  const isDark = resolvedTheme === "dark";

  return (
    <div className="min-h-screen">
      <a href="#main-content" className="skip-link">
        Skip to main content
      </a>
      <header className="app-header sticky top-0 z-30">
        <div className="mx-auto flex h-13 max-w-7xl items-center justify-between gap-4 px-4 py-2.5 sm:px-6 lg:px-8">
          <div className="flex min-w-0 items-center gap-3">
            <Link
              to="/"
              className="flex shrink-0 items-center gap-2 text-body hover:opacity-85"
              aria-label="CodexForge dashboard"
            >
              <BrandMarkIcon className="h-5 w-5 shrink-0" />
              <span className="text-sm font-semibold tracking-tight">CodexForge</span>
            </Link>

            {runPathId ? (
              <nav aria-label="Breadcrumb" className="hidden items-center gap-2 text-xs sm:flex">
                <span className="text-muted" aria-hidden="true">
                  /
                </span>
                <Link to="/" className="text-muted hover:text-body">
                  Workspace
                </Link>
                <span className="text-muted" aria-hidden="true">
                  /
                </span>
                <span className="font-mono font-medium text-body">run-{runPathId}</span>
              </nav>
            ) : null}
          </div>

          <div className="flex items-center gap-2">
            <nav aria-label="Primary navigation" className="hidden items-center gap-1 sm:flex">
              <Link
                className={
                  isDashboard
                    ? "rounded-md px-2.5 py-1 text-xs font-medium text-body"
                    : "rounded-md px-2.5 py-1 text-xs font-medium text-muted hover:text-body"
                }
                to="/"
              >
                Workspace
              </Link>
            </nav>

            <button
              type="button"
              className="button-secondary min-h-8 px-2.5 py-1 text-xs"
              aria-pressed={isDark}
              aria-label={isDark ? "Switch to light mode" : "Switch to dark mode"}
              title={isDark ? "Switch to light mode" : "Switch to dark mode"}
              onClick={toggleTheme}
            >
              {isDark ? <SunIcon className="h-3.5 w-3.5" /> : <MoonIcon className="h-3.5 w-3.5" />}
              <span className="hidden md:inline">{isDark ? "Light" : "Dark"}</span>
            </button>

            {auth.status === "authenticated" ? (
              <div className="surface-divider hidden items-center gap-2 border-l pl-2.5 sm:flex">
                <span
                  className="tone-neutral grid h-6 w-6 place-items-center rounded-full text-[11px] font-semibold"
                  aria-hidden="true"
                >
                  {accountInitial}
                </span>
                <span className="max-w-32 truncate text-xs text-muted" title={accountLabel}>
                  {accountLabel}
                </span>
                <button
                  type="button"
                  className="rounded px-2 py-1 text-xs font-medium text-muted hover:text-body"
                  onClick={() => void auth.signOut()}
                >
                  Sign out
                </button>
              </div>
            ) : null}

            {auth.status === "development_token" ? (
              <span className="status-badge tone-warning hidden sm:inline-flex">
                Local dev token
              </span>
            ) : null}
          </div>
        </div>
      </header>
      <main id="main-content" className="mx-auto max-w-7xl px-4 py-5 sm:px-6 sm:py-6 lg:px-8">
        <Outlet />
      </main>
    </div>
  );
}
