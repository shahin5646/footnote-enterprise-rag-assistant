import React from 'react';
import { AdminSummary } from '@/components/admin/AdminSummary';

export function Admin(): React.ReactElement {
  return (
    <main className="mx-auto max-w-4xl p-4 sm:p-6">
      <h1 className="mb-4 text-xl font-semibold text-slate-900 dark:text-slate-100">
        Admin Console
      </h1>
      <AdminSummary />
    </main>
  );
}
