import React from 'react';
import { History } from 'lucide-react';
import { Badge } from '@/components/ui/badge';

export interface CacheBadgeProps {
  cached: boolean;
}

export function CacheBadge({ cached }: CacheBadgeProps): React.ReactElement | null {
  if (!cached) return null;

  return (
    <Badge variant="emerald" data-testid="cache-badge">
      <History className="h-3 w-3" />
      <span>Previously verified answer</span>
    </Badge>
  );
}
