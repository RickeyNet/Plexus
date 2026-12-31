/** Download and run the Windows service package without putting the host token in a command. */
import { useState } from 'react';

import { windowsInstaller } from '@/api/serverAgents';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { CopyButton } from '@/components/CopyButton';
import { downloadBlob } from '@/lib/csv';

const ROTATE = String.raw`Import-Module .\PlexusServerAgent.psd1 -ErrorAction Stop
Set-PlexusServerAgentToken
Restart-Service PlexusServerAgent`;

function installCommand() {
  const server = typeof window !== 'undefined' && window.location.protocol === 'https:'
    ? `'${window.location.origin}'`
    : "(Read-Host 'Plexus HTTPS address')";
  return String.raw`$pin = Read-Host 'Trusted publisher thumbprint'
$signature = Get-AuthenticodeSignature .\Install-PlexusServerAgent.ps1
if ($signature.Status -eq 'Valid' -and $signature.SignerCertificate.Thumbprint -eq $pin) {
    .\Install-PlexusServerAgent.ps1 -PublisherThumbprint $pin -Server ${server} -Volumes C:
} else {
    throw 'Unexpected installer signature'
}`;
}

export function WindowsInstaller({ rotate = false }: { rotate?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  async function download() {
    setBusy(true);
    setFailed(false);
    try {
      downloadBlob('PlexusServerAgent.zip', await windowsInstaller());
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  const command = installCommand();
  return (
    <div className="stack stack-sm">
      <div className="toolbar">
        <BusyButton type="button" className="btn btn-secondary" busy={busy} onClick={() => void download()}>
          Download Windows installer (ZIP)
        </BusyButton>
      </div>
      {failed && <Callout tone="danger">Could not download the installer. Retry or use deploy/windows/server-agent from the matching Plexus release.</Callout>}
      <p>Extract the ZIP. Have your organization sign all five files with a trusted code-signing certificate. Obtain the publisher thumbprint separately.</p>
      <p>On Windows Server 2019, 2022 or 2025, open 64-bit Windows PowerShell 5.1 as administrator in the signed folder.</p>
      {rotate && (
        <>
          <p>For an installed service, run these commands and paste the new token at the hidden prompt:</p>
          <pre><code>{ROTATE}</code></pre>
          <CopyButton text={ROTATE} label="Copy rotation commands" />
        </>
      )}
      <p>For a first install, check the Plexus HTTPS address and adjust the volumes and required services, for example <code>-Volumes C:,D: -Services W32Time</code>.</p>
      <pre><code>{command}</code></pre>
      <CopyButton text={command} label="Copy install commands" />
      <p>Paste the token only at the installer’s hidden prompt. Check for an accepted report, then open <strong>Readings</strong>.</p>
    </div>
  );
}
