import { useId, useState } from 'react';

import { CustomDataError } from '@/api/customData';
import { useInventoryGroupsFull } from '@/api/inventory';
import { useJobCredentials } from '@/api/jobs';
import { useStartWorkflow, type Workflow } from '@/api/workflows';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';

import { JobInputsForm } from './JobInputsForm';
import { buildInputsPayload, seedInputValues, validateInputs, validateInputValue, type InputValue } from './jobInputs';

interface Props {
  workflow: Workflow;
  onClose: () => void;
  onStarted: (runId: number) => void;
}

/**
 * Start a workflow by hand: the inputs it asks for, the starter's credential
 * and, when a step commits, the tick that says it may. The server makes every
 * check again and stores nothing when it refuses. Mount it only while open.
 */
export function WorkflowStartModal({ workflow, onClose, onStarted }: Props) {
  const formId = useId();
  const startMut = useStartWorkflow();
  const credentialsQ = useJobCredentials();
  const schema = workflow.inputs_schema ?? [];
  const groupsQuery = useInventoryGroupsFull(schema.some((f) => f.type === 'host' || f.type === 'group'));

  const [values, setValues] = useState(() => seedInputValues(schema));
  const [inputErrors, setInputErrors] = useState<Record<string, string>>({});
  const [credentialId, setCredentialId] = useState('');
  const [confirmCommit, setConfirmCommit] = useState(false);
  // Set when the server says a step commits and this dialog could not tell (a saved job the user cannot see).
  const [mustConfirm, setMustConfirm] = useState(false);
  const [commitError, setCommitError] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  const commits = mustConfirm || Object.values(workflow.saved_jobs ?? {}).some((job) => job?.commit);

  function changeInput(name: string, value: InputValue) {
    setValues((prev) => ({ ...prev, [name]: value }));
    setInputErrors((prev) => Object.fromEntries(Object.entries(prev).filter(([key]) => key !== name)));
  }

  function blurInput(name: string) {
    const field = schema.find((f) => f.name === name);
    const message = field ? validateInputValue(field, values[name]) : null;
    if (message) setInputErrors((prev) => ({ ...prev, [name]: message }));
  }

  function start() {
    setFailure(null);
    const found = validateInputs(schema, values);
    setInputErrors(found);
    const unticked = commits && !confirmCommit;
    setCommitError(unticked ? 'Tick this to let the run commit changes to devices' : null);
    if (Object.keys(found).length > 0 || unticked) return;
    startMut.mutate(
      {
        id: workflow.id,
        body: {
          version: workflow.version,
          inputs: buildInputsPayload(schema, values),
          commit_confirmed: commits && confirmCommit,
          ...(credentialId ? { credential_id: Number(credentialId) } : {}),
        },
      },
      {
        onSuccess: (run) => onStarted(run.id),
        onError: (err) => {
          const fields = err instanceof CustomDataError ? err.fields : {};
          const inputs: Record<string, string> = {};
          for (const [key, message] of Object.entries(fields)) {
            if (key.startsWith('inputs.')) inputs[key.slice('inputs.'.length)] = message;
          }
          setInputErrors(inputs);
          if ('commit_confirmed' in fields) {
            setMustConfirm(true);
            setCommitError(fields.commit_confirmed);
          }
          setFailure(`The run was not started: ${(err as Error).message}`);
        },
      },
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={`Start Workflow: ${workflow.name}`}
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel={commits ? 'Start and Commit' : 'Start Run'}
          primaryBusyLabel="Starting…"
          primaryBusy={startMut.isPending}
          primaryDisabled={startMut.isPending}
          formId={formId}
        />
      }
    >
      <ModalForm id={formId} onSubmit={start} disabled={startMut.isPending}>
        {failure && <Callout tone="danger">{failure}</Callout>}
        <p className="text-muted">
          Every step runs its saved job as you. The run is stored only when every step passes the checks of a launch.
        </p>

        <JobInputsForm
          schema={schema}
          values={values}
          errors={inputErrors}
          onChange={changeInput}
          onBlur={blurInput}
          groups={groupsQuery.data}
          secretNames={undefined}
        />

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-credential`}>Your credential</label>
          <select
            id={`${formId}-credential`}
            className="form-select"
            value={credentialId}
            onChange={(e) => setCredentialId(e.target.value)}
          >
            <option value="">The one each step&apos;s saved job remembers for you</option>
            {(credentialsQ.data ?? []).map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
          <small className="text-muted">
            A credential chosen here is used for every step. Without one, a step whose saved job remembers none for
            you uses the default credential, when an admin set one that is yours.
          </small>
        </div>

        {commits && (
          <div className="form-group">
            <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
              <input
                type="checkbox"
                checked={confirmCommit}
                onChange={(e) => {
                  setConfirmCommit(e.target.checked);
                  setCommitError(null);
                }}
              />
              This run may commit changes to devices
            </label>
            <FieldError>{commitError}</FieldError>
          </div>
        )}
      </ModalForm>
    </Modal>
  );
}
