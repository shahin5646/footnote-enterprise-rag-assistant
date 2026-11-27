import React, { useId } from 'react';
import { LoginForm } from '@/components/auth/LoginForm';
import { Dialog } from '@/components/ui/dialog';

export interface LoginDialogProps {
  open: boolean;
  promptNotice?: string | null;
  onClose: () => void;
}

export function LoginDialog({
  open,
  promptNotice = null,
  onClose,
}: LoginDialogProps): React.ReactElement | null {
  const headingId = useId();

  return (
    <Dialog open={open} onClose={onClose} ariaLabelledBy={headingId}>
      <LoginForm
        headingId={headingId}
        headingAs="h2"
        promptNotice={promptNotice}
        onSuccess={onClose}
      />
    </Dialog>
  );
}
