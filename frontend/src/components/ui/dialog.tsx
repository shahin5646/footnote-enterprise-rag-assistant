import React, { useEffect, useRef } from 'react';
import { X } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';

export interface DialogProps {
  open: boolean;
  onClose: () => void;
  title?: string;
  ariaLabel?: string;
  ariaLabelledBy?: string;
  ariaDescribedBy?: string;
  showCloseButton?: boolean;
  className?: string;
  children: React.ReactNode;
}

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  const selector =
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  return Array.from(container.querySelectorAll<HTMLElement>(selector)).filter(
    (el) => !el.hasAttribute('hidden') && el.getAttribute('aria-hidden') !== 'true',
  );
}

export function Dialog({
  open,
  onClose,
  title,
  ariaLabel,
  ariaLabelledBy,
  ariaDescribedBy,
  showCloseButton = true,
  className,
  children,
}: DialogProps): React.ReactElement | null {
  const panelRef = useRef<HTMLDivElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!open) return;

    const previouslyFocused = document.activeElement as HTMLElement | null;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';

    const panel = panelRef.current;
    if (panel) {
      const autoTarget = panel.querySelector<HTMLElement>('[data-autofocus="true"]');
      const focusTarget = autoTarget ?? getFocusableElements(panel)[0] ?? panel;
      focusTarget.focus();
    }

    const handleKeyDown = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onCloseRef.current();
        return;
      }

      if (event.key === 'Tab' && panelRef.current) {
        const focusables = getFocusableElements(panelRef.current);
        if (focusables.length === 0) {
          event.preventDefault();
          panelRef.current.focus();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement as HTMLElement | null;
        if (event.shiftKey) {
          if (active === first || !panelRef.current.contains(active)) {
            event.preventDefault();
            last.focus();
          }
        } else if (active === last || !panelRef.current.contains(active)) {
          event.preventDefault();
          first.focus();
        }
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      document.body.style.overflow = prevOverflow;
      if (previouslyFocused && typeof previouslyFocused.focus === 'function') {
        previouslyFocused.focus();
      }
    };
  }, [open]);

  if (!open) return null;

  return (
    <div
      data-testid="dialog-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
      className="fixed inset-0 z-50 flex items-center justify-center bg-[#0e1311]/45 p-4 backdrop-blur-sm dark:bg-black/65"
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label={ariaLabel ?? (ariaLabelledBy ? undefined : title)}
        aria-labelledby={ariaLabelledBy}
        aria-describedby={ariaDescribedBy}
        tabIndex={-1}
        className={cn(
          'relative w-full max-w-md overflow-hidden rounded-2xl border border-[#dce0dd] bg-white text-[#161b18] shadow-2xl focus:outline-none dark:border-[#2b3531] dark:bg-[#18201d] dark:text-[#e8ecea]',
          className,
        )}
      >
        {title && (
          <div className="flex items-center justify-between gap-3 border-b border-[#dce0dd] px-6 py-4 dark:border-[#2b3531]">
            <h2 className="font-serif text-lg font-semibold text-[#161b18] dark:text-[#e8ecea]">
              {title}
            </h2>
            {showCloseButton && (
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label="Close dialog"
                onClick={onClose}
                className="h-9 w-9 rounded-full text-[#5b6560] hover:bg-black/5 hover:text-[#161b18] dark:text-[#94a09a] dark:hover:bg-white/10 dark:hover:text-[#e8ecea]"
              >
                <X className="h-4 w-4" />
              </Button>
            )}
          </div>
        )}

        {!title && showCloseButton && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label="Close dialog"
            onClick={onClose}
            className="absolute right-3.5 top-3.5 z-10 h-9 w-9 rounded-full text-[#5b6560] hover:bg-black/5 hover:text-[#161b18] dark:text-[#94a09a] dark:hover:bg-white/10 dark:hover:text-[#e8ecea]"
          >
            <X className="h-4 w-4" />
          </Button>
        )}

        {children}
      </div>
    </div>
  );
}
