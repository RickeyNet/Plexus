import { useEffect, useId, useState } from 'react';

import { useUploadUpgradeImage } from '@/api/upgrades';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { ProgressBar } from '@/components/ProgressBar';

interface Props {
  isOpen: boolean;
  onClose: () => void;
}

export function NewImageModal({ isOpen, onClose }: Props) {
  const upload = useUploadUpgradeImage();
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const formId = useId();

  const [prevOpen, setPrevOpen] = useState(isOpen);
  if (isOpen !== prevOpen) {
    setPrevOpen(isOpen);
    if (!isOpen) {
      setFile(null);
      setError(null);
      setProgress(null);
    }
  }

  useEffect(() => {
    if (!isOpen) upload.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!file) return;
    setError(null);
    setProgress(0);
    upload.mutate(
      {
        file,
        onProgress: setProgress,
      },
      {
        onSuccess: () => onClose(),
        onError: (err) => {
          setProgress(null);
          setError((err as Error).message);
        },
      },
    );
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="Upload Software Image"
      size="small"
      footer={
        <>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={onClose}
            disabled={upload.isPending}
          >
            Cancel
          </button>
          <button
            type="submit"
            form={formId}
            className="btn btn-primary"
            disabled={!file || upload.isPending}
          >
            {upload.isPending ? 'Uploading…' : 'Upload'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit}>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-file`}>Image file (.bin, Cisco IOS-XR .iso, .tar for a Cisco IOS stack, Junos .tgz, Arista EOS or Aruba .swi, or APC Smart-UPS .enc / .zip)</label>
          <input
            id={`${formId}-file`}
            type="file"
            className="form-input"
            accept=".bin,.SPA.bin,.iso,.tar,.tgz,.swi,.enc,.zip"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            required
          />
        </div>
        <p style={{ fontSize: '0.85em', opacity: 0.7 }}>
          Image will be stored on the server and MD5 hash will be computed
          automatically. Model pattern and version will be auto-detected from
          the filename; fill in the model pattern of a classic Cisco IOS image
          yourself. Compare the MD5 with the one on the vendor's download page:
          Plexus only proves that a device got the same copy.
          A Junos package keeps its vendor name: the release is
          read from it, and you set the model pattern. APC Smart-UPS firmware keeps its vendor name
          (e.g. SRT1025UPS_15-0.enc): the UPS ID becomes the model pattern. A
          vendor .zip holding one .enc is unpacked.
        </p>
        {progress !== null && (
          <div style={{ marginTop: '0.75rem' }}>
            <ProgressBar value={progress} size="sm" label="Image upload" />
            <p style={{ fontSize: '0.85em', marginTop: '0.35rem', opacity: 0.8 }}>
              Uploading… {progress}%
            </p>
          </div>
        )}
        {error && <Callout tone="danger">{error}</Callout>}
      </form>
    </Modal>
  );
}
