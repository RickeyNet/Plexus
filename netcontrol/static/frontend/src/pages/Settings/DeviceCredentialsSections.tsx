import { CredentialsList } from './CredentialsList';
import { SecretVariablesList } from './SecretVariablesList';

/**
 * Device logins tasks connect with, and the secret variables instructions
 * reference. Part of Settings > Authentication; users who hold the
 * `credentials` feature but are not admins see only these sections there.
 * Each list renders its own titled section, so its add button sits on the
 * section's title line.
 */
export function DeviceCredentialsSections() {
  return (
    <>
      <CredentialsList />
      <SecretVariablesList />
    </>
  );
}
