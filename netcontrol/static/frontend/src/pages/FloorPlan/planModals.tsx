// Dialogs for the plans of a floor on the Floor Plans page: upload several
// images as new plans (one request per file, in order, with progress and a
// list of the files that failed), rename a plan, replace a plan's image.
import { useId, useRef, useState } from 'react';

import { ApiError } from '@/api/client';
import {
  type GeoFloorPlan,
  useReplaceFloorPlanImage,
  useUpdateFloorPlan,
  useUploadFloorPlan,
} from '@/api/floorPlan';
import { Callout } from '@/components/Callout';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { NameInput } from '@/components/NameInput';
import { countLabel } from '@/lib/formatCount';
import { runSave } from '@/lib/recordSave';
import { useNameField } from '@/lib/useNameField';

import { ErrorBox, FieldRow, ImageFileModal } from './modals';
import { type FailedUpload, PLAN_IMAGE_ACCEPT, settleUpload, uploadInOrder } from './plans';

const PLAN_NAME_MAX = 200;

// ── Upload Floor Plans ──────────────────────────────────────────────────────

export function UploadFloorPlansModal({
  floorId,
  onClose,
  onUploaded,
}: {
  floorId: number;
  onClose: () => void;
  /** The plans created, in the order the files were chosen (none: not called). */
  onUploaded: (plans: GeoFloorPlan[]) => void;
}) {
  const id = useId();
  const upload = useUploadFloorPlan();
  const [files, setFiles] = useState<File[]>([]);
  // Remounts the file input to clear it after a run.
  const [inputKey, setInputKey] = useState(0);
  const [sending, setSending] = useState<{ n: number; total: number } | null>(null);
  const [result, setResult] = useState<{ added: number; failed: FailedUpload[] } | null>(null);
  // Plans added by earlier runs of this dialog: they stay, so Cancel reads Close.
  const [keptCount, setKeptCount] = useState(0);
  // Set when the dialog closes mid-run: the files not yet sent stay unsent.
  const closedRef = useRef(false);
  const uploading = sending !== null;

  const close = () => {
    closedRef.current = true;
    onClose();
  };

  const start = async () => {
    if (files.length === 0 || uploading) return;
    setResult(null);
    const total = files.length;
    const outcome = await uploadInOrder(
      files,
      (file) => upload.mutateAsync({ floorId, file }),
      (n) => setSending({ n, total }),
      () => closedRef.current,
    );
    if (closedRef.current) return;
    setSending(null);
    settleUpload(outcome, {
      uploaded: onUploaded,
      close: onClose,
      failures: (added, failed) => {
        setResult({ added, failed });
        setKeptCount((n) => n + added);
        // Clear the choice: Upload again sends only the files chosen next.
        setFiles([]);
        setInputKey((k) => k + 1);
      },
    });
  };

  return (
    <Modal
      isOpen
      onClose={close}
      title="Upload Floor Plans"
      size="small"
      footer={
        <ModalActions
          onClose={close}
          cancelLabel={keptCount > 0 ? 'Close' : 'Cancel'}
          primaryLabel="Upload"
          primaryDisabled={files.length === 0 || uploading}
          primaryBusy={uploading}
          primaryBusyLabel="Uploading…"
          onPrimary={() => void start()}
        />
      }
    >
      <p style={{ fontSize: '0.85rem', color: 'var(--text-muted)', marginBottom: '0.75rem' }}>
        Each image becomes a plan of this floor, named after its file. JPEG, PNG, GIF, WebP or SVG, 20 MB each.
      </p>
      <FieldRow label="Image files" htmlFor={`${id}-files`}>
        <input
          key={inputKey}
          id={`${id}-files`}
          type="file"
          multiple
          className="form-input"
          accept={PLAN_IMAGE_ACCEPT}
          disabled={uploading}
          onChange={(e) => setFiles(Array.from(e.target.files ?? []))}
        />
      </FieldRow>
      {sending && <LoadingState variant="inline" text={`Uploading ${sending.n} of ${sending.total}…`} />}
      {result && <UploadFailures added={result.added} failed={result.failed} />}
    </Modal>
  );
}

/** The files a run could not add, each with its reason; the ones added are kept. */
export function UploadFailures({ added, failed }: { added: number; failed: readonly FailedUpload[] }) {
  return (
    <Callout tone="danger" title={`${countLabel(failed.length, 'file was', 'files were')} not uploaded`}>
      <ul style={{ margin: '0.25rem 0', paddingLeft: '1.25rem' }}>
        {failed.map((f, i) => (
          <li key={`${i}-${f.name}`}>
            <strong>{f.name}</strong>: {f.message}
          </li>
        ))}
      </ul>
      {added > 0 && <div>{countLabel(added, 'other file was', 'other files were')} added as plans of this floor.</div>}
      <div>Choose the files that were not uploaded again once the problem is fixed, then select Upload.</div>
    </Callout>
  );
}

// ── Rename Plan ─────────────────────────────────────────────────────────────

export function RenamePlanModal({
  floorId,
  plan,
  onClose,
}: {
  floorId: number;
  plan: GeoFloorPlan;
  onClose: () => void;
}) {
  const id = useId();
  const update = useUpdateFloorPlan();
  const name = useNameField(
    plan.name,
    PLAN_NAME_MAX,
    'Plan name',
    (n) => `This floor already has a plan named "${n}". Choose another name.`,
  );
  const [failure, setFailure] = useState<string | null>(null);
  const formId = `${id}-form`;

  const submit = () => {
    name.touch();
    if (name.error) return;
    if (name.trimmed === plan.name) {
      onClose();
      return;
    }
    void runSave(
      () => update.mutateAsync({ floorId, planId: plan.id, body: { name: name.trimmed } }),
      name,
      setFailure,
      onClose,
      (err) => {
        if (!(err instanceof ApiError && err.status === 409)) return false;
        name.markTaken();
        return true;
      },
    );
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Rename Plan"
      size="small"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel="Rename"
          primaryDisabled={update.isPending}
          primaryBusy={update.isPending}
          primaryBusyLabel="Saving…"
          formId={formId}
        />
      }
    >
      <ModalForm id={formId} onSubmit={submit} disabled={update.isPending}>
        <NameInput
          id={id}
          label="Plan name"
          field={name}
          max={PLAN_NAME_MAX}
          help="Shown on the plan's tab. Unique on this floor."
        />
        {failure && <ErrorBox message={failure} />}
      </ModalForm>
    </Modal>
  );
}

// ── Replace Image ───────────────────────────────────────────────────────────

export function ReplacePlanImageModal({
  floorId,
  plan,
  onClose,
}: {
  floorId: number;
  plan: GeoFloorPlan;
  onClose: () => void;
}) {
  const replace = useReplaceFloorPlanImage();
  return (
    <ImageFileModal
      title={`Replace Image of ${plan.name}`}
      intro="Choose a new image for this plan: JPEG, PNG, GIF, WebP or SVG, 20 MB at most. The plan's device pins stay where they are on the drawing, so use an image of the same layout."
      primaryLabel="Replace Image"
      busy={replace.isPending}
      upload={(file) => replace.mutateAsync({ floorId, planId: plan.id, file })}
      onClose={onClose}
    />
  );
}
