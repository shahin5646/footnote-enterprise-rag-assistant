import React, { useId, useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  Eye,
  EyeOff,
  Info,
  Loader2,
  Lock,
  Mail,
  ShieldCheck,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useAuth } from '@/lib/authContext';
import { COVERED_FORMS, COVERED_FY_SPAN } from '@/lib/emptyExamples.generated';

export interface LoginFormProps {
  headingId?: string;
  headingAs?: 'h1' | 'h2';
  promptNotice?: string | null;
  onSuccess?: () => void;
}

const DEMO_EMAIL = 'test@gmail.com';
const DEMO_PASSWORD = '12345678';

export function LoginForm({
  headingId,
  headingAs = 'h1',
  promptNotice = null,
  onSuccess,
}: LoginFormProps): React.ReactElement {
  const { signInWithEmail } = useAuth();
  const emailId = useId();
  const passwordId = useId();

  const [email, setEmail] = useState(DEMO_EMAIL);
  const [password, setPassword] = useState(DEMO_PASSWORD);
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const fillDemoCredentials = (): void => {
    setEmail(DEMO_EMAIL);
    setPassword(DEMO_PASSWORD);
    setError(null);
  };

  const HeadingTag = headingAs;

  const handleSubmit = async (e: React.FormEvent<HTMLFormElement>): Promise<void> => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await signInWithEmail(email.trim(), password);
      onSuccess?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to sign in.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div>
      <div className="h-1 w-full bg-gradient-to-r from-[#1f5e43] via-emerald-600 to-[#1f5e43]/60 dark:from-emerald-500 dark:via-emerald-400 dark:to-emerald-600/60" />

      <div className="p-6 sm:p-7">
        <div className="flex flex-wrap items-center gap-2.5 pr-10">
          <span className="font-serif text-xl font-semibold tracking-tight text-[#161b18] dark:text-[#e8ecea]">
            Footnote
            <sup className="ml-0.5 text-[11px] font-medium text-[#1f5e43] dark:text-emerald-400">
              1
            </sup>
          </span>
          <span className="inline-flex items-center gap-1 rounded-full border border-[#1f5e43]/25 bg-[#1f5e43]/10 px-2.5 py-0.5 text-[11px] font-medium text-[#1f5e43] dark:border-emerald-800/70 dark:bg-emerald-950/60 dark:text-emerald-300">
            <ShieldCheck className="h-3 w-3" aria-hidden="true" />
            <span>Invite-only</span>
          </span>
        </div>

        <HeadingTag
          id={headingId}
          className="mt-4 font-serif text-2xl font-semibold tracking-tight text-[#161b18] dark:text-[#e8ecea]"
        >
          Sign in to Footnote
        </HeadingTag>
        <p className="mt-1.5 text-xs leading-relaxed text-[#5b6560] dark:text-[#94a09a]">
          Driftwood Capital&apos;s SEC filings assistant with verified, page-cited answers.
        </p>

        {promptNotice && (
          <div
            data-testid="login-prompt-notice"
            className="mt-4 flex items-start gap-2 rounded-xl border border-[#1f5e43]/20 bg-[#1f5e43]/5 px-3 py-2 text-xs text-[#161b18] dark:border-emerald-800/60 dark:bg-emerald-950/35 dark:text-emerald-100"
          >
            <Info
              className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#1f5e43] dark:text-emerald-400"
              aria-hidden="true"
            />
            <span>{promptNotice}</span>
          </div>
        )}

        <div
          data-testid="demo-credentials-box"
          className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#dce0dd] bg-[#f6f7f6]/80 px-3 py-2 text-xs text-[#2c332f] dark:border-[#2b3531] dark:bg-[#111715] dark:text-[#cbd3cf]"
        >
          <div>
            <span className="font-medium text-[#161b18] dark:text-[#e8ecea]">Demo login:</span>{' '}
            <code className="font-mono text-[11px]">{DEMO_EMAIL}</code> /{' '}
            <code className="font-mono text-[11px]">{DEMO_PASSWORD}</code>
          </div>
          <button
            type="button"
            onClick={fillDemoCredentials}
            className="font-medium text-[#1f5e43] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#1f5e43] dark:text-emerald-400"
          >
            Use demo account
          </button>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)} className="mt-4 space-y-4">
          <div>
            <label
              htmlFor={emailId}
              className="block text-xs font-medium text-[#2c332f] dark:text-[#cbd3cf]"
            >
              Work email
            </label>
            <div className="relative mt-1.5">
              <Mail
                className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[#6b7570] dark:text-[#86938c]"
                aria-hidden="true"
              />
              <input
                id={emailId}
                name="email"
                type="email"
                required
                data-autofocus="true"
                autoComplete="email"
                placeholder="analyst@driftwoodcapital.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="w-full rounded-xl border border-[#dce0dd] bg-[#f6f7f6]/70 py-2.5 pl-9 pr-3 text-sm text-[#161b18] placeholder:text-[#7a847e] transition-colors focus:border-[#1f5e43] focus:bg-white focus:outline-none focus:ring-2 focus:ring-[#1f5e43]/20 dark:border-[#2b3531] dark:bg-[#111715] dark:text-[#e8ecea] dark:placeholder:text-[#6f7c75] dark:focus:border-emerald-500 dark:focus:bg-[#0e1311] dark:focus:ring-emerald-500/20"
              />
            </div>
          </div>

          <div>
            <label
              htmlFor={passwordId}
              className="block text-xs font-medium text-[#2c332f] dark:text-[#cbd3cf]"
            >
              Password
            </label>
            <div className="relative mt-1.5">
              <Lock
                className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[#6b7570] dark:text-[#86938c]"
                aria-hidden="true"
              />
              <input
                id={passwordId}
                name="password"
                type={showPassword ? 'text' : 'password'}
                required
                autoComplete="current-password"
                placeholder="Enter your password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="w-full rounded-xl border border-[#dce0dd] bg-[#f6f7f6]/70 py-2.5 pl-9 pr-10 text-sm text-[#161b18] placeholder:text-[#7a847e] transition-colors focus:border-[#1f5e43] focus:bg-white focus:outline-none focus:ring-2 focus:ring-[#1f5e43]/20 dark:border-[#2b3531] dark:bg-[#111715] dark:text-[#e8ecea] dark:placeholder:text-[#6f7c75] dark:focus:border-emerald-500 dark:focus:bg-[#0e1311] dark:focus:ring-emerald-500/20"
              />
              <button
                type="button"
                aria-label={showPassword ? 'Hide password' : 'Show password'}
                onClick={() => setShowPassword((prev) => !prev)}
                className="absolute right-2 top-1/2 inline-flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-lg text-[#5b6560] hover:bg-black/5 hover:text-[#161b18] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#1f5e43] dark:text-[#94a09a] dark:hover:bg-white/10 dark:hover:text-[#e8ecea]"
              >
                {showPassword ? (
                  <EyeOff className="h-4 w-4" aria-hidden="true" />
                ) : (
                  <Eye className="h-4 w-4" aria-hidden="true" />
                )}
              </button>
            </div>
          </div>

          {error && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800 dark:border-rose-800/80 dark:bg-rose-950/40 dark:text-rose-200"
            >
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-600 dark:text-rose-400" />
              <span>{error}</span>
            </div>
          )}

          <Button
            type="submit"
            disabled={submitting}
            className="h-10 w-full gap-2 rounded-xl bg-[#161b18] text-sm font-medium text-white shadow-sm transition-colors hover:bg-[#1f5e43] focus-visible:ring-[#1f5e43] dark:bg-[#e8ecea] dark:text-[#0e1311] dark:hover:bg-emerald-300"
          >
            {submitting ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                <span>Signing in...</span>
              </>
            ) : (
              <>
                <span>Sign in</span>
                <ArrowRight className="h-4 w-4" aria-hidden="true" />
              </>
            )}
          </Button>
        </form>

        <div className="mt-5 flex flex-wrap items-center justify-between gap-2 border-t border-[#dce0dd]/80 pt-3.5 text-[11px] text-[#5b6560] dark:border-[#2b3531]/80 dark:text-[#94a09a]">
          <span>SEC {COVERED_FORMS} · {COVERED_FY_SPAN}</span>
          <span>Invite-only access</span>
        </div>
      </div>
    </div>
  );
}
