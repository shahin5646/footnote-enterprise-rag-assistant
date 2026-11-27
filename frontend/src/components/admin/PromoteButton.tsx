import React from 'react';
import { Button } from '@/components/ui/button';

export interface PromoteButtonProps {
  promoted: boolean;
  promoting: boolean;
  onPromote: () => void;
}

export function PromoteButton({
  promoted,
  promoting,
  onPromote,
}: PromoteButtonProps): React.ReactElement {
  return (
    <Button
      type="button"
      size="sm"
      variant={promoted ? 'outline' : 'default'}
      disabled={promoted || promoting}
      onClick={onPromote}
    >
      {promoting
        ? 'Promoting...'
        : promoted
          ? 'Promoted to golden candidate'
          : 'Promote to golden candidate'}
    </Button>
  );
}
