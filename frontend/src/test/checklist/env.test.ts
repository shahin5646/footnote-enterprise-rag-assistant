import { describe, it, expect } from 'vitest';
import { assertSafeClientEnv, getClientEnv } from '@/lib/env';

describe('env (Checklist UI Rule 12)', () => {
  it('allows public VITE_* config including VITE_SUPABASE_ANON_KEY', () => {
    const cfg = getClientEnv({
      VITE_API_BASE_URL: 'https://api.footnote.example',
      VITE_SUPABASE_URL: 'https://proj.supabase.co',
      VITE_SUPABASE_ANON_KEY: 'public-anon-jwt',
    });
    expect(cfg.apiBaseUrl).toBe('https://api.footnote.example');
    expect(cfg.supabaseUrl).toBe('https://proj.supabase.co');
    expect(cfg.supabaseAnonKey).toBe('public-anon-jwt');
  });

  it('fails if any VITE_* env variable contains SECRET, SERVICE_ROLE, or unauthorized KEY', () => {
    expect(() =>
      assertSafeClientEnv({ VITE_SUPABASE_SERVICE_ROLE_KEY: 'bad' }),
    ).toThrow(/Unsafe client env/i);

    expect(() =>
      assertSafeClientEnv({ VITE_OPENAI_SECRET: 'bad' }),
    ).toThrow(/Unsafe client env/i);

    expect(() =>
      assertSafeClientEnv({ VITE_OPENAI_API_KEY: 'bad' }),
    ).toThrow(/Unauthorized client API key/i);
  });
});
