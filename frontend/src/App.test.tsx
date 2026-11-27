import { describe, it, expect, vi, afterEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import App from './App';

describe('App', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, '', '/');
  });

  it('renders the Footnote editorial header and privacy-safe scope pill', () => {
    window.history.pushState({}, '', '/');
    render(<App />);
    expect(screen.getByRole('link', { name: /Footnote/i })).toHaveTextContent('Footnote1');
    expect(screen.getByText('Driftwood Capital filings assistant')).toBeInTheDocument();
    const scopePill = screen.getByTestId('header-scope-pill');
    expect(scopePill).toHaveTextContent(/SEC 10-K \/ 10-Q · FY21-FY25/i);
    expect(scopePill.textContent).not.toMatch(/\d+\s+companies/i);
  });

  it('opens login dialog on landing when signed out, dismisses cleanly, and prompts on signed-out query', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch');
    window.history.pushState({}, '', '/');
    render(<App />);

    const dialog = await screen.findByRole('dialog', { name: /Sign in to Footnote/i });
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveAttribute('aria-modal', 'true');

    fireEvent.click(screen.getByRole('button', { name: 'Close dialog' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', {
        name: "How did Apple's iPhone net sales change in fiscal 2025?",
      }),
    );

    expect(screen.getByRole('dialog', { name: /Sign in to Footnote/i })).toBeInTheDocument();
    expect(screen.getByTestId('login-prompt-notice')).toHaveTextContent(
      /Sign in with your Driftwood email/i,
    );
    expect(screen.queryByText("I can't answer that right now")).not.toBeInTheDocument();
    expect(fetchSpy).not.toHaveBeenCalled();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(screen.getByRole('dialog', { name: /Sign in to Footnote/i })).toBeInTheDocument();
  });

  it('lazy-loads /login and /admin routes', async () => {
    window.history.pushState({}, '', '/login');
    const { unmount } = render(<App />);
    expect(
      await screen.findByRole('heading', { name: /Sign in to Footnote/i }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    unmount();

    window.history.pushState({}, '', '/admin');
    render(<App />);
    expect(
      await screen.findByRole('heading', { name: /Admin Console/i }),
    ).toBeInTheDocument();
  });
});
