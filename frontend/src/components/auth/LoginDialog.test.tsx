import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { LoginDialog } from '@/components/auth/LoginDialog';
import { AuthContext, type AuthContextValue } from '@/lib/authContext';

function renderWithAuth(
  ui: React.ReactElement,
  overrides: Partial<AuthContextValue> = {},
): void {
  const value: AuthContextValue = {
    session: null,
    loading: false,
    signInWithEmail: vi.fn().mockResolvedValue(undefined),
    signOut: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
  render(<AuthContext.Provider value={value}>{ui}</AuthContext.Provider>);
}

describe('LoginDialog', () => {
  it('submits trimmed email and password, toggles visibility, and closes on success', async () => {
    const signInWithEmail = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();

    renderWithAuth(<LoginDialog open onClose={onClose} />, { signInWithEmail });

    expect(screen.getByRole('dialog', { name: /Sign in to Footnote/i })).toBeInTheDocument();
    expect(screen.getByText('Invite-only')).toBeInTheDocument();
    expect(screen.getByText(/SEC 10-K \/ 10-Q · FY21-FY25/i)).toBeInTheDocument();

    const emailInput = screen.getByLabelText('Work email') as HTMLInputElement;
    const passwordInput = screen.getByLabelText('Password') as HTMLInputElement;
    expect(emailInput).toHaveFocus();
    expect(emailInput.value).toBe('test@gmail.com');
    expect(passwordInput.value).toBe('12345678');
    expect(passwordInput.type).toBe('password');

    fireEvent.click(screen.getByRole('button', { name: 'Show password' }));
    expect(passwordInput.type).toBe('text');

    fireEvent.change(emailInput, { target: { value: '  analyst@driftwoodcapital.com  ' } });
    fireEvent.change(passwordInput, { target: { value: 'secret-pass' } });
    expect(emailInput.value).toBe('analyst@driftwoodcapital.com');
    expect(passwordInput.value).toBe('secret-pass');

    fireEvent.click(screen.getByRole('button', { name: 'Use demo account' }));
    expect(emailInput.value).toBe('test@gmail.com');
    expect(passwordInput.value).toBe('12345678');

    fireEvent.change(emailInput, { target: { value: '  analyst@driftwoodcapital.com  ' } });
    fireEvent.change(passwordInput, { target: { value: 'secret-pass' } });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));

    await waitFor(() => {
      expect(signInWithEmail).toHaveBeenCalledWith(
        'analyst@driftwoodcapital.com',
        'secret-pass',
      );
      expect(onClose).toHaveBeenCalledTimes(1);
    });
  });

  it('displays auth error alert and supports backdrop and Escape dismissal', async () => {
    const signInWithEmail = vi.fn().mockRejectedValue(new Error('Invalid login credentials'));
    const onClose = vi.fn();

    renderWithAuth(
      <LoginDialog
        open
        promptNotice="Sign in to ask questions."
        onClose={onClose}
      />,
      { signInWithEmail },
    );

    expect(screen.getByTestId('login-prompt-notice')).toHaveTextContent(
      'Sign in to ask questions.',
    );

    fireEvent.change(screen.getByLabelText('Work email'), {
      target: { value: 'analyst@driftwoodcapital.com' },
    });
    fireEvent.change(screen.getByLabelText('Password'), {
      target: { value: 'wrong' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid login credentials');
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.mouseDown(screen.getByTestId('dialog-backdrop'));
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});
