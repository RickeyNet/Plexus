// What a failed save of the IPAM source dialog shows, worded by the server.
import { toCustomDataError } from '@/api/customData';
import { serverFieldErrors } from '@/lib/serverFieldErrors';

export interface SourceSaveFailure {
  /** A refused Sync Scope (bad key or CIDR): shown under that field. */
  syncScope?: string;
  /** Any other failure: shown above the form. */
  message?: string;
}

export function sourceSaveFailure(err: unknown): SourceSaveFailure {
  const syncScope = serverFieldErrors(err).sync_scope;
  if (syncScope) return { syncScope };
  const failure = toCustomDataError(err);
  return { message: failure instanceof Error ? failure.message : String(err) };
}
