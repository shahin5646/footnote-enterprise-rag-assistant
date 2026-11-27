import React, { Suspense, lazy, useCallback, useEffect, useRef, useState } from 'react';
import { BrowserRouter, Link, Route, Routes, useLocation } from 'react-router-dom';
import { Info, Moon, Sun } from 'lucide-react';
import { LoginDialog } from '@/components/auth/LoginDialog';
import { Button } from '@/components/ui/button';
import { AuthProvider } from '@/lib/auth';
import { useAuth } from '@/lib/authContext';
import { COVERED_FORMS, COVERED_FY_SPAN } from '@/lib/emptyExamples.generated';
import { Chat } from '@/pages/Chat';

const Admin = lazy(() => import('@/pages/Admin').then((m) => ({ default: m.Admin })));
const Login = lazy(() => import('@/pages/Login').then((m) => ({ default: m.Login })));

function AppShell(): React.ReactElement {
  const { session, loading, signOut } = useAuth();
  const location = useLocation();
  const [dark, setDark] = useState(false);
  const [loginOpen, setLoginOpen] = useState(false);
  const [loginNotice, setLoginNotice] = useState<string | null>(null);
  const [dismissedLanding, setDismissedLanding] = useState(false);
  const prevSessionRef = useRef(session);

  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark);
  }, [dark]);

  useEffect(() => {
    const wasSignedIn = Boolean(prevSessionRef.current);
    prevSessionRef.current = session;

    if (session) {
      setLoginOpen(false);
      setLoginNotice(null);
      setDismissedLanding(false);
      return;
    }

    if (wasSignedIn) {
      setDismissedLanding(true);
      return;
    }

    if (location.pathname === '/login') {
      setLoginOpen(false);
      return;
    }

    if (!loading && location.pathname === '/' && !dismissedLanding) {
      setLoginNotice(null);
      setLoginOpen(true);
    }
  }, [loading, session, location.pathname, dismissedLanding]);

  const handleCloseLogin = useCallback((): void => {
    setLoginOpen(false);
    setLoginNotice(null);
    if (location.pathname === '/') {
      setDismissedLanding(true);
    }
  }, [location.pathname]);

  const handleOpenLogin = useCallback(
    (reason?: string): void => {
      if (location.pathname === '/login') return;
      setLoginNotice(reason ?? null);
      setLoginOpen(true);
    },
    [location.pathname],
  );

  const handleRequireLogin = useCallback(
    (reason?: string): void => {
      handleOpenLogin(
        reason ?? 'Sign in with your Driftwood email to ask questions and inspect cited filings.',
      );
    },
    [handleOpenLogin],
  );

  const role =
    typeof session?.user?.app_metadata?.role === 'string'
      ? session.user.app_metadata.role.toLowerCase()
      : '';
  const showAdminLink = role === 'partner' || role === 'admin';

  return (
    <div className="min-h-screen bg-[#f6f7f6] text-[#161b18] dark:bg-[#0e1311] dark:text-[#e8ecea]">
      <header className="flex h-14 items-center justify-between border-b border-[#dce0dd] bg-[#ffffff]/90 px-4 backdrop-blur-sm dark:border-[#2b3531] dark:bg-[#151b18]/95">
        <div className="flex items-baseline gap-3">
          <Link to="/" className="font-serif text-lg font-semibold tracking-tight text-[#161b18] dark:text-[#e8ecea]">
            Footnote<sup className="ml-0.5 text-[11px] font-medium text-[#1f5e43] dark:text-emerald-400">1</sup>
          </Link>
          <span className="hidden text-xs text-[#5b6560] sm:inline dark:text-[#94a09a]">
            Driftwood Capital filings assistant
          </span>
        </div>

        <nav className="flex items-center gap-2">
          <span
            data-testid="header-scope-pill"
            className="hidden items-center gap-1.5 rounded-full border border-[#dce0dd] bg-[#f6f7f6] px-3 py-1 text-xs font-medium text-[#3b443f] md:inline-flex dark:border-[#2b3531] dark:bg-[#18201d] dark:text-[#c7d0cb]"
          >
            <Info className="h-3.5 w-3.5 text-[#5b6560] dark:text-[#94a09a]" aria-hidden="true" />
            <span>SEC {COVERED_FORMS} · {COVERED_FY_SPAN}</span>
          </span>
          {showAdminLink && (
            <Link
              to="/admin"
              className="rounded-full px-2.5 py-1 text-xs font-medium hover:bg-black/5 dark:hover:bg-white/10"
            >
              Admin
            </Link>
          )}
          <Button
            size="icon"
            variant="ghost"
            aria-label="Toggle color theme"
            className="h-8 w-8 rounded-full border border-[#dce0dd] bg-white hover:bg-slate-100 dark:border-[#2b3531] dark:bg-[#18201d] dark:hover:bg-white/10"
            onClick={() => setDark((prev) => !prev)}
          >
            {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
          </Button>
          {session ? (
            <Button
              size="sm"
              variant="outline"
              className="rounded-full border-[#dce0dd] bg-white px-3.5 text-xs dark:border-[#2b3531] dark:bg-[#18201d]"
              onClick={() => void signOut()}
            >
              Sign out
            </Button>
          ) : (
            <Button
              size="sm"
              variant="outline"
              className="rounded-full border-[#dce0dd] bg-white px-3.5 text-xs hover:bg-slate-100 dark:border-[#2b3531] dark:bg-[#18201d] dark:hover:bg-white/10"
              onClick={() => handleOpenLogin()}
            >
              Sign in
            </Button>
          )}
        </nav>
      </header>

      <Suspense fallback={<div className="p-6 text-xs text-slate-500 dark:text-slate-400">Loading...</div>}>
        <Routes>
          <Route path="/" element={<Chat onRequireLogin={handleRequireLogin} />} />
          <Route path="/login" element={<Login />} />
          <Route path="/admin" element={<Admin />} />
        </Routes>
      </Suspense>

      <LoginDialog
        open={loginOpen}
        promptNotice={loginNotice}
        onClose={handleCloseLogin}
      />
    </div>
  );
}

export default function App(): React.ReactElement {
  return (
    <AuthProvider>
      <BrowserRouter>
        <AppShell />
      </BrowserRouter>
    </AuthProvider>
  );
}
