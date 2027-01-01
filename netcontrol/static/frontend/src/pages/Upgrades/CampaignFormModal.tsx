import { useId, useMemo, useState } from 'react';

import { groupLabel, type InventoryGroupFull, useInventoryGroupsFull } from '@/api/inventory';
import { useCredentials } from '@/api/compliance';
import {
  type UpgradeCampaign,
  type UpgradeCampaignInput,
  type UpgradeCampaignOptions,
  type UpgradeImage,
  useCreateUpgradeCampaign,
  useUpdateUpgradeCampaign,
  useUpgradeCampaign,
  useUpgradeDeviceTypes,
  useUpgradeImages,
} from '@/api/upgrades';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { parseBoundedInt } from '@/lib/numberInput';

import {
  deviceSupport,
  holdBeforeCommit,
  imageServerProblem,
  imagesForDevices,
  isEpldImage,
  isLockedInEdit,
} from './helpers';

interface Props {
  mode: 'create' | 'edit';
  campaignId?: number;
  onClose: () => void;
}

interface ImageMapRow {
  pattern: string;
  image: string;
}

// The EPLD image map is edited as rows, like the image map.
// The design check choice is two checkboxes of its own.
type FormOptions = Required<Omit<UpgradeCampaignOptions, 'epld_image_map' | 'design_checks'>>;

const DEFAULT_OPTIONS: FormOptions = {
  skip_backup: false,
  skip_md5: false,
  skip_health_check: false,
  hold_before_commit: false,
  issu: false,
  skip_epld: false,
  commit_pending_install: false,
  allow_degraded_chassis: false,
  skip_tls_verify: false,
  allow_unsafe_updates: false,
  accept_password_reset: false,
  image_server_url: '',
  parallel: 4,
  retries: 2,
};

type BooleanOptionKey =
  | 'skip_backup'
  | 'skip_md5'
  | 'skip_health_check'
  | 'hold_before_commit'
  | 'issu'
  | 'skip_epld'
  | 'commit_pending_install'
  | 'allow_degraded_chassis'
  | 'skip_tls_verify'
  | 'allow_unsafe_updates'
  | 'accept_password_reset';

const BOOLEAN_OPTIONS: { key: BooleanOptionKey; label: string; help?: string }[] = [
  { key: 'skip_backup', label: 'Skip config backup' },
  { key: 'skip_md5', label: 'Skip image checksum' },
  {
    key: 'skip_tls_verify',
    label: 'Skip HTTPS certificate check',
    help:
      'Aruba AOS-CX only: Transfer sends the image over HTTPS. Turn this on for a ' +
      'switch with a self-signed certificate. The switch is then not authenticated ' +
      'before the campaign credential is sent to it.',
  },
  {
    key: 'skip_health_check',
    label: 'Skip health check',
    help:
      'Skips the Prestage health check only. The standby supervisor, module ' +
      'and boot variable checks still apply.',
  },
  {
    key: 'hold_before_commit',
    label: 'Hold before commit',
    help:
      'After the reload and every check pass, wait for someone to click Commit ' +
      'instead of committing. The switch rolls back on its own if nobody commits ' +
      'before its auto-abort timer runs out. IOS-XE install mode and IOS-XR ' +
      'only: it has no effect on NX-OS, Arista EOS, Aruba AOS-CX and Netgear ' +
      'ProSAFE, which keep the release they boot. IOS-XR has no auto-abort timer, and refuses a held ' +
      'upgrade that would commit itself.',
  },
  {
    key: 'issu',
    label: 'ISSU (in-service upgrade)',
    help:
      'IOS-XE: two supervisors or StackWise Virtual only. NX-OS: only when the ' +
      'switch says no module is disrupted. If an NX-OS ISSU fails partway, the ' +
      'switch reloads and traffic stops. After one to 10.5(3) or later the switch ' +
      'still needs a reload for its new BIOS and EPLD; Plexus does not reload it.',
  },
  {
    key: 'skip_epld',
    label: 'Skip EPLD upgrade (NX-OS)',
    help:
      'From 10.5(3) an NX-OS image also upgrades the EPLDs of the switch. Turn this ' +
      'on to leave them as they are. Other platforms ignore it. Upgrade EPLD, an ' +
      'optional step after Verify, can still upgrade them later.',
  },
  {
    key: 'commit_pending_install',
    label: 'Commit a pending install before activating',
    help:
      'If the switch is running a version that was activated but never committed, ' +
      'run install commit first. Without this the activate is refused.',
  },
  {
    key: 'allow_degraded_chassis',
    label: 'Allow a degraded chassis',
    help:
      'Continue when the standby supervisor is not STANDBY HOT or a module is ' +
      'not ok before the reload. Leave off unless the fault is known and accepted. ' +
      'ISSU ignores this.',
  },
  {
    key: 'allow_unsafe_updates',
    label: 'Allow non-failsafe component updates',
    help:
      'Aruba AOS-CX only: some parts of the switch cannot recover if their update is ' +
      'cut off. Without this, Activate refuses a switch that needs one. Turn it on ' +
      'only when the switch cannot lose power during the reload.',
  },
  {
    key: 'accept_password_reset',
    label: 'I have checked that sign-in passwords survive this upgrade',
    help:
      'Netgear M4300 only, from 12.0.15.7 or earlier to 12.0.17.6 or later: user, ' +
      'line and enable passwords stored as salted MD5 and SNMPv3 MD5 and SHA ' +
      'passwords are not kept. Have console access. SNMPv3 monitoring may stop ' +
      'until those passwords are set again.',
  },
];

function parseObject(value: unknown): Record<string, unknown> {
  if (typeof value === 'string') {
    try {
      return JSON.parse(value) as Record<string, unknown>;
    } catch {
      return {};
    }
  }
  if (value && typeof value === 'object') return value as Record<string, unknown>;
  return {};
}

type PickerHost = { id: number; device_type?: string | null };

function autoSelectImage(pattern: string, images: UpgradeImage[]): string {
  if (!pattern) return images[0]?.filename ?? '';
  const match = images.find((img) =>
    (img.model_pattern || '').toLowerCase().includes(pattern.toLowerCase()),
  );
  return (match || images[0])?.filename ?? '';
}

function rowsToMap(rows: ImageMapRow[]): Record<string, string> {
  const map: Record<string, string> = {};
  for (const r of rows) {
    const p = r.pattern.trim();
    if (p && r.image) map[p] = r.image;
  }
  return map;
}

/** The rows of a model pattern -> image map. `offered` are the images to pick
 *  from; a row keeps the one it has. `name` tells two maps' fields apart. */
function ImageMapRows({
  rows,
  images,
  offered,
  name = '',
  placeholder,
  onChange,
}: {
  rows: ImageMapRow[];
  images: UpgradeImage[];
  offered: UpgradeImage[];
  name?: string;
  placeholder: string;
  onChange: (rows: ImageMapRow[]) => void;
}) {
  const setRow = (i: number, patch: Partial<ImageMapRow>) =>
    onChange(rows.map((r, idx) => (idx === i ? { ...r, ...patch } : r)));
  return (
    <>
      {rows.map((row, i) => (
        <div
          key={i}
          style={{
            display: 'flex',
            gap: '0.5rem',
            marginBottom: '0.5rem',
          }}
        >
          <input
            className="form-input"
            placeholder={placeholder}
            aria-label={`${name}Model pattern ${i + 1}`}
            value={row.pattern}
            onChange={(e) => setRow(i, { pattern: e.target.value })}
            style={{ flex: 1 }}
          />
          <select
            className="form-select"
            value={row.image}
            onChange={(e) => setRow(i, { image: e.target.value })}
            aria-label={`${name}Image for pattern ${i + 1}`}
            style={{ flex: 2 }}
          >
            {images.length === 0 && <option value="">No images uploaded</option>}
            {images
              .filter((img) => offered.includes(img) || img.filename === row.image)
              .map((img) => (
                <option key={img.id} value={img.filename}>
                  {img.filename} ({img.model_pattern || 'no pattern'} / v
                  {img.version || '?'})
                </option>
              ))}
          </select>
          <button
            type="button"
            className="btn btn-sm btn-secondary"
            onClick={() => onChange(rows.filter((_, idx) => idx !== i))}
            aria-label={`Remove ${name}mapping ${i + 1}`}
          >
            ×
          </button>
        </div>
      ))}
      <button
        type="button"
        className="btn btn-sm btn-secondary"
        onClick={() => onChange([...rows, { pattern: '', image: offered[0]?.filename ?? '' }])}
      >
        + Add {name}Mapping
      </button>
    </>
  );
}

export function CampaignFormModal({ mode, campaignId, onClose }: Props) {
  const isEdit = mode === 'edit';
  const create = useCreateUpgradeCampaign();
  const update = useUpdateUpgradeCampaign();
  const imagesQ = useUpgradeImages();
  const supportQ = useUpgradeDeviceTypes();
  const groupsQ = useInventoryGroupsFull(true);
  const credsQ = useCredentials();
  const campaignQ = useUpgradeCampaign(isEdit ? campaignId ?? null : null);

  const images = useMemo(() => imagesQ.data || [], [imagesQ.data]);
  const softwareImages = useMemo(() => images.filter((img) => !isEpldImage(img)), [images]);
  const groups = groupsQ.data || [];
  const creds = credsQ.data || [];
  const existing: UpgradeCampaign | undefined = isEdit ? campaignQ.data : undefined;

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [credentialId, setCredentialId] = useState<number | ''>('');
  const [imageMapRows, setImageMapRows] = useState<ImageMapRow[]>([
    { pattern: '9200', image: '' },
  ]);
  const [epldRows, setEpldRows] = useState<ImageMapRow[]>([]);
  const [hostIds, setHostIds] = useState<Set<number>>(new Set());
  const [adHocIps, setAdHocIps] = useState('');
  const [options, setOptions] = useState<FormOptions>(
    DEFAULT_OPTIONS,
  );
  const [designChecks, setDesignChecks] = useState(false);
  const [designFail, setDesignFail] = useState(false);
  // The numeric options are edited as raw text so the field can be cleared
  // and retyped; they are parsed and clamped on submit.
  const [parallelText, setParallelText] = useState(String(DEFAULT_OPTIONS.parallel));
  const [retriesText, setRetriesText] = useState(String(DEFAULT_OPTIONS.retries));
  const [error, setError] = useState<string | null>(null);
  const [mapError, setMapError] = useState<string | null>(null);
  const [targetError, setTargetError] = useState<string | null>(null);
  const formId = useId();
  const [hydrated, setHydrated] = useState(false);

  const support = supportQ.data;
  const pickedHosts: PickerHost[] = groups.flatMap((g) => g.hosts || []).filter((h) => hostIds.has(h.id));
  const fittingImages = imagesForDevices(
    softwareImages,
    pickedHosts.map((h) => h.device_type),
    support,
  );
  // Files that hold EPLDs only: never the image of a switch, so they have a map of their own.
  const epldImages = images.filter(isEpldImage);
  const issuUnavailable =
    pickedHosts.length > 0 &&
    !pickedHosts.some((h) => deviceSupport(h.device_type, support)?.steps.includes('issu') ?? true);
  // A device type with no upgrade methods cannot be added. One already in the
  // campaign can still be unticked.
  const refusalFor = (h: PickerHost) => deviceSupport(h.device_type, support)?.refusal || '';
  const addable = (h: PickerHost) => !refusalFor(h);

  const lockedIps = useMemo(() => {
    const set = new Set<string>();
    if (!existing) return set;
    for (const d of existing.devices) {
      if (isLockedInEdit(d)) set.add(d.ip_address);
    }
    return set;
  }, [existing]);

  // Hydrate state from campaign + apply default image once images load. This
  // runs during render (guarded by `hydrated`) so it seeds the editable draft
  // exactly once per open, before paint. `images` is read but intentionally
  // not a guard key: a background images refetch must not overwrite
  // user-edited rows.
  if (!hydrated) {
    if (isEdit) {
      if (existing && !imagesQ.isPending) {
        const opts = parseObject(existing.options);
        const map = parseObject(existing.image_map);
        const rows: ImageMapRow[] = Object.entries(map).map(([k, v]) => ({
          pattern: k,
          image: String(v),
        }));
        setName(existing.name);
        setDescription(existing.description || '');
        setCredentialId(
          typeof opts.credential_id === 'number' ? opts.credential_id : '',
        );
        setImageMapRows(rows.length ? rows : [{ pattern: '', image: softwareImages[0]?.filename ?? '' }]);
        setEpldRows(
          Object.entries(parseObject(opts.epld_image_map)).map(([pattern, image]) => ({ pattern, image: String(image) })),
        );
        const parallel =
          typeof opts.parallel === 'number' ? opts.parallel : DEFAULT_OPTIONS.parallel;
        const retries =
          typeof opts.retries === 'number' ? opts.retries : DEFAULT_OPTIONS.retries;
        setOptions({
          skip_backup: Boolean(opts.skip_backup),
          skip_md5: Boolean(opts.skip_md5),
          skip_health_check: Boolean(opts.skip_health_check),
          hold_before_commit: holdBeforeCommit(opts),
          issu: Boolean(opts.issu),
          skip_epld: Boolean(opts.skip_epld),
          commit_pending_install: Boolean(opts.commit_pending_install),
          allow_degraded_chassis: Boolean(opts.allow_degraded_chassis),
          skip_tls_verify: Boolean(opts.skip_tls_verify),
          allow_unsafe_updates: Boolean(opts.allow_unsafe_updates),
          accept_password_reset: Boolean(opts.accept_password_reset),
          image_server_url: typeof opts.image_server_url === 'string' ? opts.image_server_url : '',
          parallel,
          retries,
        });
        const design = parseObject(opts.design_checks);
        setDesignChecks(design.enabled === true);
        setDesignFail(design.enabled === true && design.fail_on_new === true);
        setParallelText(String(parallel));
        setRetriesText(String(retries));
        const ids = new Set<number>();
        const ips: string[] = [];
        for (const d of existing.devices) {
          if (d.host_id) ids.add(d.host_id);
          else ips.push(d.ip_address);
        }
        setHostIds(ids);
        setAdHocIps(ips.join('\n'));
        setHydrated(true);
      }
    } else if (!imagesQ.isPending) {
      setImageMapRows([
        { pattern: '9200', image: autoSelectImage('9200', softwareImages) },
      ]);
      setHydrated(true);
    }
  }

  const toggleHost = (id: number, checked: boolean) => {
    setTargetError(null);
    setHostIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const toggleGroup = (group: InventoryGroupFull, checked: boolean) => {
    const editableHosts = (group.hosts || []).filter(
      (h) => !lockedIps.has(h.ip_address),
    );
    setTargetError(null);
    setHostIds((prev) => {
      const next = new Set(prev);
      for (const h of editableHosts) {
        if (checked && !addable(h)) continue;
        if (checked) next.add(h.id);
        else next.delete(h.id);
      }
      return next;
    });
  };

  const groupCheckboxState = (group: InventoryGroupFull): 'all' | 'some' | 'none' => {
    const hosts = group.hosts || [];
    if (hosts.length === 0) return 'none';
    const editable = hosts.filter((h) => !lockedIps.has(h.ip_address));
    const scope = (editable.length > 0 ? editable : hosts).filter((h) => addable(h) || hostIds.has(h.id));
    if (scope.length === 0) return 'none';
    const checked = scope.filter((h) => hostIds.has(h.id)).length;
    if (checked === 0) return 'none';
    if (checked === scope.length) return 'all';
    return 'some';
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setMapError(null);
    setTargetError(null);

    const map = rowsToMap(imageMapRows);
    if (Object.keys(map).length === 0) {
      setMapError('Add at least one image mapping');
      return;
    }
    const ips = adHocIps
      .split(/[\n,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (hostIds.size === 0 && ips.length === 0) {
      setTargetError('Select at least one device or enter ad-hoc IPs');
      return;
    }

    const imageServer = options.image_server_url.trim();
    // Shown inline beside the field and in the footer.
    if (imageServerProblem(imageServer)) {
      setError(imageServerProblem(imageServer));
      return;
    }

    const body: UpgradeCampaignInput = {
      name,
      description,
      image_map: map,
      credential_id: credentialId ? Number(credentialId) : null,
      host_ids: Array.from(hostIds),
      ad_hoc_ips: ips,
      options: {
        ...options,
        design_checks: { enabled: designChecks, fail_on_new: designChecks && designFail },
        image_server_url: imageServer,
        epld_image_map: rowsToMap(epldRows),
        parallel: parseBoundedInt(parallelText, 1, 8, DEFAULT_OPTIONS.parallel),
        retries: parseBoundedInt(retriesText, 0, 5, DEFAULT_OPTIONS.retries),
      },
    };

    const onError = (err: unknown) => setError((err as Error).message);
    if (isEdit && campaignId != null) {
      update.mutate(
        { id: campaignId, body },
        { onSuccess: () => onClose(), onError },
      );
    } else {
      create.mutate(body, { onSuccess: () => onClose(), onError });
    }
  };

  const isPending = isEdit
    ? campaignQ.isPending || imagesQ.isPending || groupsQ.isPending || credsQ.isPending
    : imagesQ.isPending || groupsQ.isPending || credsQ.isPending;
  const isSubmitting = create.isPending || update.isPending;
  const title = isEdit ? 'Edit Campaign' : 'Create Upgrade Campaign';
  // The save error, or the validation message whose field (shown inline
  // there as well) may be off screen.
  const footerError = error ?? mapError ?? targetError;

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={title}
      footer={
        <>
          {/* In the pinned footer, beside the button that raised it: the form
              is taller than the modal, so a message in the body can be
              scrolled out of view when Save is pressed. */}
          {footerError && (
            <span
              role="alert"
              className="modal-footer-start text-danger"
              style={{ flex: '1 1 0', minWidth: 0, fontSize: '0.9em', overflowWrap: 'anywhere' }}
            >
              {footerError}
            </span>
          )}
          <button
            type="button"
            className="btn btn-secondary"
            onClick={onClose}
            disabled={isSubmitting}
          >
            Cancel
          </button>
          <button
            type="submit"
            form={formId}
            className="btn btn-primary"
            disabled={isSubmitting || isPending}
          >
            {isSubmitting
              ? isEdit
                ? 'Saving…'
                : 'Creating…'
              : isEdit
                ? 'Save Changes'
                : 'Create Campaign'}
          </button>
        </>
      }
    >
      {isPending ? (
        <LoadingState />
      ) : (
        <form id={formId} onSubmit={handleSubmit}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-name`}>Campaign Name</label>
            <input
              id={`${formId}-name`}
              className="form-input"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Q2 2026 IOS-XE 17.15 Upgrade"
            />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-description`}>Description</label>
            <textarea
              id={`${formId}-description`}
              className="form-input"
              rows={2}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Optional description…"
            />
          </div>

          <fieldset
            style={{
              border: '1px solid var(--border)',
              borderRadius: 8,
              padding: '1rem',
              marginBottom: '1rem',
            }}
          >
            <legend style={{ fontWeight: 600, padding: '0 0.5rem' }}>
              Image Map
            </legend>
            <p style={{ fontSize: '0.85em', opacity: 0.7, marginTop: 0 }}>
              Map model patterns to images. Patterns are matched longest-first.
              APC Smart-UPS devices take the mapped image whose UPS ID matches
              theirs (use the UPS ID, e.g. 1025, as the pattern). A campaign holds
              either UPS devices or other devices, not both.
            </p>
            <ImageMapRows
              rows={imageMapRows}
              images={images}
              offered={fittingImages}
              placeholder="Model pattern (e.g. 9200)"
              onChange={(rows) => {
                setMapError(null);
                setImageMapRows(rows);
              }}
            />
            <FieldError>{mapError}</FieldError>
          </fieldset>

          {(epldImages.length > 0 || epldRows.length > 0) && (
            <fieldset
              style={{
                border: '1px solid var(--border)',
                borderRadius: 8,
                padding: '1rem',
                marginBottom: '1rem',
              }}
            >
              <legend style={{ fontWeight: 600, padding: '0 0.5rem' }}>
                EPLD images (NX-OS)
              </legend>
              <p style={{ fontSize: '0.85em', opacity: 0.7, marginTop: 0 }}>
                For the optional step Upgrade EPLD on releases up to 10.5(2),
                which have their EPLDs in a file of their own. From 10.5(3) the
                NX-OS image holds them, and nothing is needed here.
              </p>
              <ImageMapRows
                rows={epldRows}
                images={images}
                offered={epldImages}
                name="EPLD "
                placeholder="Model pattern (e.g. C93180YC)"
                onChange={setEpldRows}
              />
            </fieldset>
          )}

          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-credential`}>Credential</label>
            <select
              id={`${formId}-credential`}
              className="form-select"
              value={credentialId}
              onChange={(e) =>
                setCredentialId(e.target.value ? Number(e.target.value) : '')
              }
            >
              <option value="">Use default service credential</option>
              {creds.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name || `Credential ${c.id}`}
                </option>
              ))}
            </select>
            <small className="text-muted" style={{ fontSize: '0.85em' }}>
              Leave unset to run with the service credential configured in
              Settings.
            </small>
          </div>

          <fieldset
            style={{
              border: '1px solid var(--border)',
              borderRadius: 8,
              padding: '1rem',
              marginBottom: '1rem',
            }}
          >
            <legend style={{ fontWeight: 600, padding: '0 0.5rem' }}>
              Target Devices
            </legend>
            {lockedIps.size > 0 && (
              <p style={{ fontSize: '0.85em', color: 'var(--warning)', marginTop: 0 }}>
                {lockedIps.size} device(s) are running or waiting for Commit and
                cannot be removed.
              </p>
            )}
            <div style={{ maxHeight: 250, overflowY: 'auto' }}>
              {groups.map((g) => {
                const state = groupCheckboxState(g);
                return (
                  <div key={g.id} style={{ marginBottom: '0.75rem' }}>
                    <label
                      style={{
                        fontWeight: 600,
                        display: 'flex',
                        alignItems: 'center',
                        gap: '0.5rem',
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={state === 'all'}
                        ref={(el) => {
                          if (el) el.indeterminate = state === 'some';
                        }}
                        onChange={(e) => toggleGroup(g, e.target.checked)}
                      />
                      {groupLabel(g)} ({(g.hosts || []).length} hosts)
                    </label>
                    <div style={{ marginLeft: '1.5rem' }}>
                      {(g.hosts || []).map((h) => {
                        const locked = lockedIps.has(h.ip_address);
                        return (
                          <label
                            key={h.id}
                            style={{
                              display: 'flex',
                              alignItems: 'center',
                              gap: '0.5rem',
                              fontSize: '0.9em',
                            }}
                          >
                            <input
                              type="checkbox"
                              checked={hostIds.has(h.id)}
                              disabled={locked || (!addable(h) && !hostIds.has(h.id))}
                              onChange={(e) => toggleHost(h.id, e.target.checked)}
                            />
                            {h.hostname || h.ip_address}{' '}
                            <span style={{ opacity: 0.5 }}>{h.ip_address}</span>
                            {h.model && (
                              <code style={{ fontSize: '0.8em' }}>{h.model}</code>
                            )}
                            {!addable(h) && (
                              <span style={{ fontSize: '0.75em', opacity: 0.6 }} title={refusalFor(h)}>
                                (cannot be upgraded)
                              </span>
                            )}
                            {locked && (
                              <span style={{ fontSize: '0.75em', opacity: 0.6 }}>
                                (running or waiting for Commit)
                              </span>
                            )}
                          </label>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
            <div className="form-group" style={{ marginTop: '0.75rem' }}>
              <label className="form-label" htmlFor={`${formId}-adhoc-ips`}>Ad-hoc IPs (one per line)</label>
              <textarea
                id={`${formId}-adhoc-ips`}
                className="form-input"
                rows={2}
                value={adHocIps}
                onChange={(e) => {
                  setAdHocIps(e.target.value);
                  setTargetError(null);
                }}
                placeholder={'192.0.2.1\n192.0.2.2'}
                aria-describedby={`${formId}-adhoc-ips-help`}
              />
              <div className="form-help" id={`${formId}-adhoc-ips-help`}>
                For Cisco IOS-XE and classic Cisco IOS devices only. Add any other device, such as NX-OS, to the inventory and select it above.
              </div>
            </div>
            <FieldError>{targetError}</FieldError>
          </fieldset>

          <fieldset
            style={{
              border: '1px solid var(--border)',
              borderRadius: 8,
              padding: '1rem',
              marginBottom: '1rem',
            }}
          >
            <legend style={{ fontWeight: 600, padding: '0 0.5rem' }}>
              Options
            </legend>
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: '1fr 1fr',
                gap: '0.5rem',
              }}
            >
              {BOOLEAN_OPTIONS.map(({ key, label, help }) => (
                <div key={key}>
                  <label
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: '0.5rem',
                    }}
                  >
                    <input
                      type="checkbox"
                      checked={options[key]}
                      disabled={key === 'issu' && issuUnavailable && !options.issu}
                      aria-describedby={help ? `${formId}-${key}-help` : undefined}
                      onChange={(e) =>
                        setOptions((o) => ({ ...o, [key]: e.target.checked }))
                      }
                    />
                    {label}
                  </label>
                  {help && (
                    <div className="form-help" id={`${formId}-${key}-help`}>
                      {help}
                    </div>
                  )}
                </div>
              ))}
              <div>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                  <input
                    type="checkbox"
                    checked={designChecks}
                    aria-describedby={`${formId}-design-checks-help`}
                    onChange={(e) => setDesignChecks(e.target.checked)}
                  />
                  Run design checks before and after
                </label>
                <div className="form-help" id={`${formId}-design-checks-help`}>
                  Runs the design checks that cover each inventory device before Activate and after its
                  reload, and shows what newly fails. A check that already failed is not blamed on the
                  upgrade. Each device is read once more for it, before and after.
                </div>
              </div>
              <div>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                  <input
                    type="checkbox"
                    checked={designChecks && designFail}
                    disabled={!designChecks}
                    aria-describedby={`${formId}-design-fail-help`}
                    onChange={(e) => setDesignFail(e.target.checked)}
                  />
                  A new design check failure fails the comparison
                </label>
                <div className="form-help" id={`${formId}-design-fail-help`}>
                  A check that newly fails then counts like a loss in the state after the reload. A check
                  that could not be read never does.
                </div>
              </div>
            </div>
            <div style={{ display: 'flex', gap: '1rem', marginTop: '0.75rem' }}>
              <div className="form-group" style={{ flex: 1 }}>
                <label className="form-label" htmlFor={`${formId}-parallel`}>Parallel Workers</label>
                <input
                  id={`${formId}-parallel`}
                  type="number"
                  className="form-input"
                  min={1}
                  max={8}
                  required
                  value={parallelText}
                  onChange={(e) => setParallelText(e.target.value)}
                />
              </div>
              <div className="form-group" style={{ flex: 1 }}>
                <label className="form-label" htmlFor={`${formId}-retries`}>SSH Retries</label>
                <input
                  id={`${formId}-retries`}
                  type="number"
                  className="form-input"
                  min={0}
                  max={5}
                  required
                  value={retriesText}
                  onChange={(e) => setRetriesText(e.target.value)}
                />
              </div>
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-image-server`}>
                Image server (Netgear M4300)
              </label>
              <input
                id={`${formId}-image-server`}
                className="form-input"
                value={options.image_server_url}
                placeholder="tftp://192.0.2.20/"
                aria-describedby={`${formId}-image-server-help`}
                aria-invalid={Boolean(imageServerProblem(options.image_server_url.trim()))}
                onChange={(e) => {
                  setError(null);
                  setOptions((o) => ({ ...o, image_server_url: e.target.value }));
                }}
              />
              <FieldError>{imageServerProblem(options.image_server_url.trim())}</FieldError>
              <div className="form-help" id={`${formId}-image-server-help`}>
                An M4300 copies the image itself from a TFTP server that you run. TFTP is not
                encrypted or authenticated. Without it, copy the image to the backup slot by hand.
                A Netgear stack reloads as a whole, so every member is down at once.
              </div>
            </div>
          </fieldset>
        </form>
      )}
    </Modal>
  );
}
