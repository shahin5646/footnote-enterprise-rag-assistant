import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { CacheBadge } from '@/components/chat/CacheBadge';

describe('CacheBadge (Checklist UI Rule 10)', () => {
  it('labels cached answers as previously verified and omits badge when uncached', () => {
    const { rerender } = render(<CacheBadge cached={false} />);
    expect(screen.queryByTestId('cache-badge')).not.toBeInTheDocument();

    rerender(<CacheBadge cached={true} />);
    expect(screen.getByTestId('cache-badge')).toHaveTextContent(
      'Previously verified answer',
    );
  });
});
