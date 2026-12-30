import { useId } from 'react';

import { useIsAdmin } from '@/api/auth';
import { useMakeSupportFile } from '@/api/deviceDefinitions';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { downloadText } from '@/lib/csv';

/**
 * Make support file on the device page, for a device no definition fits (its
 * type is unknown): a limited SNMP walk with addresses, names, serial numbers,
 * contacts and community strings replaced by invented ones. The whole file is
 * shown before it is saved to the administrator's computer; Plexus neither
 * keeps it nor sends it anywhere. Administrators only (the server checks).
 */
export function SupportFileButton({ hostId, deviceType }: { hostId: number; deviceType: string | undefined }) {
  const id = useId();
  const isAdmin = useIsAdmin();
  const make = useMakeSupportFile();
  // undefined: the device's type is not read yet.
  const unknown = deviceType !== undefined && ['', 'unknown'].includes(deviceType.trim().toLowerCase());
  if (!isAdmin || !unknown) return null;
  const file = make.data;
  const replaced = Object.entries(file?.replaced ?? {});
  // Closing forgets the file: it lives in this page only until it is saved.
  const close = () => make.reset();
  return (
    <>
      <BusyButton
        className="btn btn-sm btn-secondary"
        busy={make.isPending}
        busyLabel="Reading device…"
        title="Read a limited part of what this device reports over SNMP and replace its private values, to help write a device definition for it"
        onClick={() => make.mutate(hostId)}
      >
        Make support file
      </BusyButton>
      {make.isError && (
        <span role="alert" className="text-danger" style={{ alignSelf: 'center', fontSize: '0.88em' }}>
          No support file: {make.error.message}
        </span>
      )}
      {file && (
        <Modal
          isOpen
          onClose={close}
          title="Support file"
          size="medium"
          footer={
            <>
              <button type="button" className="btn btn-secondary" onClick={close}>
                Discard
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => downloadText(file.file_name, file.content, 'application/json')}
              >
                Save file
              </button>
            </>
          }
        >
          <div className="stack">
            <div>
              Read the whole file before you save it. Plexus has not stored it and sends it nowhere: saving puts it
              on this computer only, and what you do with it then is up to you.
            </div>
            <div>
              {file.rows} {file.rows === 1 ? 'row' : 'rows'}.{' '}
              {replaced.length > 0
                ? `Replaced by invented values: ${replaced.map(([kind, count]) => `${count} ${kind}`).join(', ')}.`
                : 'Nothing private was found to replace.'}
            </div>
            {file.incomplete && (
              <Callout tone="warning" title="Part of the walk is missing">
                The device stopped answering or the file reached its size limit. The rows below are what was read.
              </Callout>
            )}
            <div className="form-group">
              <label className="form-label" htmlFor={`${id}-file`}>
                File contents
              </label>
              <textarea
                id={`${id}-file`}
                className="form-input"
                rows={18}
                readOnly
                spellCheck={false}
                style={{ fontFamily: 'monospace' }}
                value={file.content}
              />
              <small>
                A value Plexus could not recognise as private is left as the device sent it. Do not save the file if
                you see one.
              </small>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
