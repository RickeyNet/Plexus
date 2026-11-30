import { useId, useState } from 'react';

import { McpTokenRecord, useUpdateMcpTokenExpiry } from '@/api/settings';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { formatBackendDate } from '@/lib/datetime';

import { initialExpiry, validateExpiryDate } from './aiAccess';
import { TokenExpiryField } from './TokenExpiryField';

interface McpTokenExpiryModalProps {
  token: McpTokenRecord;
  expiryDefaultDays: number;
  expiryMaxDays: number;
  onClose: () => void;
}

/**
 * Changes the expiry date of an active MCP token. The date starts at the token's current one, or
 * at the default for a token that has none.
 */
export function McpTokenExpiryModal({ token, expiryDefaultDays, expiryMaxDays, onClose }: McpTokenExpiryModalProps) {
  const update = useUpdateMcpTokenExpiry();
  const id = useId();
  const [expiresAt, setExpiresAt] = useState(() => initialExpiry(token, expiryDefaultDays));
  const [touched, setTouched] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const error = validateExpiryDate(expiresAt, expiryMaxDays);

  const submit = () => {
    setTouched(true);
    if (error) return;
    setFailure(null);
    update.mutate(
      { id: token.id, expires_at: expiresAt },
      { onSuccess: onClose, onError: (e) => setFailure((e as Error).message) },
    );
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      size="small"
      title="Change expiry"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel="Save expiry"
          primaryBusy={update.isPending}
          primaryBusyLabel="Saving…"
          onPrimary={submit}
        />
      }
    >
      {failure && (
        <Callout tone="danger" title="The expiry was not changed">
          {failure} Check the date and try again.
        </Callout>
      )}
      <p>
        Token <strong>{token.name}</strong>, currently{' '}
        {token.expires_at ? `valid through ${formatBackendDate(token.expires_at)}` : 'without an expiry date'}.
      </p>
      <TokenExpiryField
        id={`${id}-expires`}
        value={expiresAt}
        expiryMaxDays={expiryMaxDays}
        error={touched ? error : undefined}
        autoFocus
        onChange={setExpiresAt}
        onBlur={() => setTouched(true)}
      />
    </Modal>
  );
}
