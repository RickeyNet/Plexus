/** Admin-only Ansible environment catalogue. Writes carry the revision the admin saw. */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface EnvironmentDraft {
  name: string;
  description: string;
  pins: { ansible_core: string; collections: string[]; packages: string[] };
}

interface CheckResult {
  ok: boolean;
  error: string;
  server?: string;
  image?: string;
  ansible_core?: string;
  collections?: string[];
}

export interface AnsibleEnvironment extends EnvironmentDraft {
  id: number;
  version: number;
  revision: number;
  digest: string;
  used_by: string[];
  checked_at: string | null;
  check_result: CheckResult | null;
}

const path = '/ansible-environments';
const queryKey = ['ansible-environments'] as const;

export function useAnsibleEnvironments() {
  return useQuery({
    queryKey,
    queryFn: ({ signal }) => apiRequest<{ environments: AnsibleEnvironment[] }>(path, { signal }),
  });
}

function useEnvironmentMutation<T>(mutationFn: (input: T) => Promise<unknown>) {
  const client = useQueryClient();
  return useMutation({ mutationFn, onSettled: () => client.invalidateQueries({ queryKey }) });
}

export function useSaveEnvironment() {
  return useEnvironmentMutation(({ draft, editing }: { draft: EnvironmentDraft; editing?: AnsibleEnvironment }) =>
    editing
      ? apiRequest(`${path}/${editing.id}`, { method: 'PUT', body: { ...draft, revision: editing.revision } })
      : apiRequest(path, { method: 'POST', body: draft }),
  );
}

export function useCheckEnvironment() {
  return useEnvironmentMutation(({ id, revision }: AnsibleEnvironment) =>
    apiRequest(`${path}/${id}/check?revision=${revision}`, { method: 'POST' }),
  );
}

export function useDeleteEnvironment() {
  return useEnvironmentMutation(({ id, revision }: AnsibleEnvironment) =>
    apiRequest(`${path}/${id}?revision=${revision}`, { method: 'DELETE' }),
  );
}
