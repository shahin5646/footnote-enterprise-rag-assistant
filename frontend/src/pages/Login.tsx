import React from 'react';
import { useNavigate } from 'react-router-dom';
import { LoginForm } from '@/components/auth/LoginForm';

export function Login(): React.ReactElement {
  const navigate = useNavigate();

  return (
    <div className="flex min-h-[calc(100vh-3.5rem)] items-center justify-center bg-[#f6f7f6] p-4 dark:bg-[#0e1311]">
      <div className="w-full max-w-md overflow-hidden rounded-2xl border border-[#dce0dd] bg-white shadow-lg dark:border-[#2b3531] dark:bg-[#18201d]">
        <LoginForm headingAs="h1" onSuccess={() => navigate('/', { replace: true })} />
      </div>
    </div>
  );
}
