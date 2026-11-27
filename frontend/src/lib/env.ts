export interface ClientEnv {
  apiBaseUrl: string;
  supabaseUrl: string;
  supabaseAnonKey: string;
}

const FORBIDDEN_VITE_KEY_PARTS = ['SECRET', 'SERVICE_ROLE'] as const;

export function assertSafeClientEnv(envObj: Record<string, unknown>): void {
  for (const rawKey of Object.keys(envObj)) {
    if (!rawKey.startsWith('VITE_')) continue;
    const upper = rawKey.toUpperCase();
    for (const bad of FORBIDDEN_VITE_KEY_PARTS) {
      if (upper.includes(bad)) {
        throw new Error(`Unsafe client env variable detected: ${rawKey}`);
      }
    }
    if (upper.includes('KEY') && upper !== 'VITE_SUPABASE_ANON_KEY') {
      throw new Error(`Unauthorized client API key variable detected: ${rawKey}`);
    }
  }
}

export function getClientEnv(override?: Record<string, unknown>): ClientEnv {
  const raw: Record<string, unknown> =
    override ?? (import.meta.env as unknown as Record<string, unknown>);
  assertSafeClientEnv(raw);

  const apiBaseUrl =
    typeof raw.VITE_API_BASE_URL === 'string' && raw.VITE_API_BASE_URL.trim()
      ? raw.VITE_API_BASE_URL.trim().replace(/\/+$/, '')
      : 'http://localhost:8000';
  const supabaseUrl =
    typeof raw.VITE_SUPABASE_URL === 'string' ? raw.VITE_SUPABASE_URL.trim() : '';
  const supabaseAnonKey =
    typeof raw.VITE_SUPABASE_ANON_KEY === 'string'
      ? raw.VITE_SUPABASE_ANON_KEY.trim()
      : '';

  if (override !== undefined && (!supabaseUrl || !supabaseAnonKey)) {
    throw new Error('VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY are required.');
  }

  return {
    apiBaseUrl,
    supabaseUrl,
    supabaseAnonKey,
  };
}
