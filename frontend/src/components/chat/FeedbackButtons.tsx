import React, { useState } from 'react';
import { ThumbsDown, ThumbsUp } from 'lucide-react';
import { Button } from '@/components/ui/button';

export interface FeedbackButtonsProps {
  disabled?: boolean;
  onRate: (rating: 1 | -1) => Promise<void> | void;
}

export function FeedbackButtons({
  disabled = false,
  onRate,
}: FeedbackButtonsProps): React.ReactElement {
  const [selected, setSelected] = useState<1 | -1 | null>(null);

  const handleClick = async (rating: 1 | -1): Promise<void> => {
    setSelected(rating);
    await onRate(rating);
  };

  return (
    <div className="flex items-center gap-1.5" role="group" aria-label="Answer feedback">
      <Button
        size="icon"
        variant={selected === 1 ? 'default' : 'outline'}
        disabled={disabled}
        aria-label="Thumbs up"
        aria-pressed={selected === 1}
        className="h-10 w-10"
        onClick={() => void handleClick(1)}
      >
        <ThumbsUp className="h-4 w-4" />
      </Button>
      <Button
        size="icon"
        variant={selected === -1 ? 'default' : 'outline'}
        disabled={disabled}
        aria-label="Thumbs down"
        aria-pressed={selected === -1}
        className="h-10 w-10"
        onClick={() => void handleClick(-1)}
      >
        <ThumbsDown className="h-4 w-4" />
      </Button>
    </div>
  );
}
