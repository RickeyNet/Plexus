import { useMemo, useState } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { useDeleteWorkflow, useWorkflows, type Workflow } from '@/api/workflows';
import { Badge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { formatBackendDateTime } from '@/lib/datetime';
import { canWriteFeature } from '@/lib/tabGating';

import { VISIBILITY_LABELS } from './savedJobs';
import { WorkflowEditor } from './WorkflowEditor';
import { WorkflowRunList, WorkflowRunPage } from './WorkflowRun';
import { WorkflowStartModal } from './WorkflowStartModal';
import { workflowRunIdFromPath, workflowRunPath } from './workflows';

type EditorState = { mode: 'create' } | { mode: 'edit' | 'copy' | 'view'; id: number };

/**
 * Delegator > Workflows: saved jobs and approvals run as steps. Everyone with
 * `jobs` reads the ones shared with them; creating and copying need Modify,
 * editing and deleting also being the owner or an admin; Start needs Modify
 * and a workflow the user can start as it is. Under the list are
 * the runs; `/job-workflows/runs/<id>` is the page of one run.
 */
export function WorkflowsTab() {
  const { pathname } = useLocation();
  const runId = workflowRunIdFromPath(pathname);
  if (runId != null) {
    return (
      <div className="stack">
        <WorkflowRunPage key={runId} runId={runId} />
      </div>
    );
  }
  return <WorkflowList />;
}

function WorkflowList() {
  const { data: auth } = useAuthStatus();
  const canWrite = canWriteFeature('jobs', auth);
  const listQuery = useWorkflows();
  const deleteMut = useDeleteWorkflow();
  const confirmDelete = useConfirmDelete();

  const [query, setQuery] = useState('');
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [starting, setStarting] = useState<Workflow | null>(null);
  const navigate = useNavigate();

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (listQuery.data ?? [])
      .filter((w) => !q || [w.name, w.description, w.owner_name].some((t) => (t ?? '').toLowerCase().includes(q)))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [listQuery.data, query]);

  return (
    <div className="stack">
      <div className="toolbar">
        <input
          className="form-input"
          placeholder="Search workflows…"
          aria-label="Search workflows"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          style={{ width: 220 }}
        />
        <span className="toolbar-spacer" />
        {canWrite && <button className="btn btn-primary" onClick={() => setEditor({ mode: 'create' })}>+ New Workflow</button>}
      </div>

      {listQuery.error && !listQuery.data ? (
        <QueryError what="workflows" query={listQuery} />
      ) : (
        listQuery.isPending && <LoadingState />
      )}
      {listQuery.data && (shown.length === 0 ? (
        <EmptyState
          message={
            listQuery.data.length > 0
              ? 'No workflows match the search'
              : canWrite
                ? 'No workflows yet. Select + New Workflow to join saved jobs into steps.'
                : 'No workflows are shared with you.'
          }
        />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {shown.map((workflow) => (
            <WorkflowRow
              key={workflow.id}
              workflow={workflow}
              canWrite={canWrite}
              onOpen={(mode) => setEditor({ mode, id: workflow.id })}
              onStart={() => setStarting(workflow)}
              onDelete={() =>
                void confirmDelete(
                  'workflow',
                  workflow.name,
                  () => deleteMut.mutateAsync(workflow.id),
                  'Runs already started from it go on.',
                )
              }
            />
          ))}
        </div>
      ))}

      <WorkflowRunList />

      {starting && (
        <WorkflowStartModal
          key={`${starting.id}:${starting.version}`}
          workflow={starting}
          onClose={() => setStarting(null)}
          onStarted={(runId) => {
            setStarting(null);
            void navigate(workflowRunPath(runId));
          }}
        />
      )}

      {editor && (
        <WorkflowEditor
          key={editor.mode === 'create' ? 'create' : `${editor.mode}-${editor.id}`}
          mode={editor.mode}
          workflowId={editor.mode === 'create' ? undefined : editor.id}
          onClose={() => setEditor(null)}
        />
      )}
    </div>
  );
}

function WorkflowRow({
  workflow,
  canWrite,
  onOpen,
  onStart,
  onDelete,
}: {
  workflow: Workflow;
  canWrite: boolean;
  onOpen: (mode: 'edit' | 'copy' | 'view') => void;
  onStart: () => void;
  onDelete: () => void;
}) {
  const steps = workflow.graph?.steps?.length ?? 0;
  const reasons = workflow.problems.map((p) => p.message).join(' ');
  const mayEdit = canWrite && workflow.can_edit;
  return (
    <div className="card card-sm" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-4)', flexWrap: 'wrap' }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap', overflowWrap: 'anywhere' }}>
          {workflow.name}
          <Badge>{VISIBILITY_LABELS[workflow.visibility] ?? workflow.visibility}</Badge>
          {workflow.problems.length > 0 && <Badge tone="danger">Needs attention</Badge>}
        </div>
        {workflow.description && <div style={{ fontSize: '0.85rem', marginTop: '0.25rem', overflowWrap: 'anywhere' }}>{workflow.description}</div>}
        <div className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.25rem', overflowWrap: 'anywhere' }}>
          {steps} step{steps === 1 ? '' : 's'} • Owner: {workflow.owner_name || 'none'} •{' '}
          {workflow.last_started_at ? `Last started: ${formatBackendDateTime(workflow.last_started_at)}` : 'Never started'}
        </div>
        {reasons && <div style={{ fontSize: '0.85rem', marginTop: '0.25rem', color: 'var(--danger)', overflowWrap: 'anywhere' }}>{reasons}</div>}
      </div>
      <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
        {canWrite && workflow.can_start && (
          <button className="btn btn-sm btn-primary" onClick={onStart}>Start</button>
        )}
        {mayEdit ? (
          <button className="btn btn-sm btn-secondary" onClick={() => onOpen('edit')}>Edit</button>
        ) : (
          <button className="btn btn-sm btn-secondary" onClick={() => onOpen('view')}>View</button>
        )}
        {canWrite && <button className="btn btn-sm btn-secondary" onClick={() => onOpen('copy')}>Copy</button>}
        {mayEdit && <button className="btn btn-sm btn-danger" onClick={onDelete}>Delete</button>}
      </div>
    </div>
  );
}
