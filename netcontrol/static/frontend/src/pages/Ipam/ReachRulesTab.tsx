import { useId, useMemo, useState } from 'react';

import { useIsAdmin } from '@/api/auth';
import { CustomDataError } from '@/api/customData';
import {
  type ReachRule,
  type ReachRuleInput,
  type ReachSite,
  type RuleReach,
  useCreateReachRule,
  useDeleteReachRule,
  useReachRules,
  useReachRuleSites,
  useUpdateReachRule,
} from '@/api/ipamReach';
import { Badge } from '@/components/Badge';
import { CardHeader, CatalogueBody, Dash, RowActions, SaveFailure } from '@/components/CatalogueParts';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { FieldError } from '@/components/FieldError';
import { GuideLink } from '@/components/GuideLink';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { bitsOf, compareIpText, parseIpNetwork } from '@/lib/ipNetwork';
import { runSave } from '@/lib/recordSave';
import { serverFieldErrors } from '@/lib/serverFieldErrors';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { REACH_LABELS, REACH_TITLES } from './helpers';

/**
 * The IPAM page's Reach rules tab: whether a range is routed across the
 * network or stays local at a site or cloud network, for the sources that do not report it
 * (read with IPAM access, changed by admins).
 */

const NOTE_MAX = 500;
const EVERY_SITE = 'Every site';
const CLOUD_GROUP = 'Cloud networks';
const REACH_ORDER: readonly RuleReach[] = ['local', 'routed'];
// The form fields a server field error can name.
const FIELDS = ['subnet', 'site_key', 'site_label', 'reach', 'note'];

/** The site a rule names, or "Every site". */
function siteName(rule: Pick<ReachRule, 'site_key' | 'site_label'>): string {
  return rule.site_key ? rule.site_label || rule.site_key : EVERY_SITE;
}

/** How a delete confirmation names a rule. */
function ruleName(rule: ReachRule): string {
  return rule.site_key ? `${rule.subnet} at ${siteName(rule)}` : `${rule.subnet} for every site`;
}

const isCloudKey = (key: string) => key.startsWith('cloud:');

function siteOptionLabel(site: ReachSite): string {
  return site.org_name ? `${site.label} (${site.org_name})` : site.label;
}

/** By subnet (address order), the rule for every site first, then by site name. */
function compareRules(a: ReachRule, b: ReachRule): number {
  return (
    compareIpText(a.subnet, b.subnet) ||
    Number(Boolean(a.site_key)) - Number(Boolean(b.site_key)) ||
    siteName(a).localeCompare(siteName(b))
  );
}

/** The subnet field's own check: a network in CIDR form, not one address. */
function subnetProblem(text: string): string {
  if (!text) return 'Enter a subnet, such as 192.0.2.0/24.';
  const net = parseIpNetwork(text);
  if (!net) return 'Enter a subnet in CIDR form, such as 192.0.2.0/24.';
  if (net.len === bitsOf(net.version)) return 'That is one address, not a subnet.';
  return '';
}

/** Adds (`rule` null) or edits a reach rule. */
export function ReachRuleModal({
  rule,
  sites,
  sitesState,
  onClose,
}: {
  rule: ReachRule | null;
  sites: ReachSite[];
  sitesState: 'ready' | 'loading' | 'failed';
  onClose: () => void;
}) {
  const id = useId();
  const formId = `${id}-form`;
  const create = useCreateReachRule();
  const update = useUpdateReachRule();
  const saving = create.isPending || update.isPending;
  const [subnet, setSubnet] = useState(rule?.subnet ?? '');
  const [siteKey, setSiteKey] = useState(rule?.site_key ?? '');
  const [reach, setReach] = useState<RuleReach>(rule?.reach ?? 'local');
  const [note, setNote] = useState(rule?.note ?? '');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);

  // The rule's own site stays a choice when the latest collections no longer list it.
  const options = useMemo(() => {
    const list = sites.map((s) => ({ value: s.site_key, label: siteOptionLabel(s) }));
    if (rule?.site_key && !sites.some((s) => s.site_key === rule.site_key)) {
      const where = isCloudKey(rule.site_key) ? 'discoveries' : 'collections';
      list.unshift({ value: rule.site_key, label: `${siteName(rule)} (not in the latest ${where})` });
    }
    return list;
  }, [sites, rule]);
  const cloudOptions = options.filter((o) => isCloudKey(o.value));

  const optionElement = (o: (typeof options)[number]) => (
    <option key={o.value} value={o.value}>
      {o.label}
    </option>
  );

  const clearError = (key: string) => setErrors((prev) => ({ ...prev, [key]: '' }));

  const submit = () => {
    const text = subnet.trim();
    const problem = subnetProblem(text);
    setErrors({ subnet: problem });
    if (problem) return;
    const site = sites.find((s) => s.site_key === siteKey);
    const body: ReachRuleInput = {
      subnet: text,
      site_key: siteKey,
      site_label: siteKey ? (site?.label ?? (siteKey === rule?.site_key ? rule.site_label : '')) : '',
      reach,
      note: note.trim(),
    };
    void runSave(
      () => (rule ? update.mutateAsync({ id: rule.id, body }) : create.mutateAsync(body)),
      null,
      setFailure,
      onClose,
      (err) => {
        if (err instanceof CustomDataError && err.status === 409) {
          setErrors({ subnet: err.message });
          return true;
        }
        const fields = serverFieldErrors(err);
        if (Object.keys(fields).some((k) => FIELDS.includes(k))) {
          setErrors(fields);
          return true;
        }
        return false;
      },
    );
  };

  const field = (key: string) => ({
    id: `${id}-${key}`,
    'aria-invalid': !!errors[key],
    'aria-describedby': `${id}-${key}-error`,
  });

  return (
    <Modal
      isOpen
      onClose={onClose}
      size="small"
      title={rule ? 'Edit reach rule' : 'Add reach rule'}
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel={rule ? 'Save reach rule' : 'Add reach rule'}
          primaryBusy={saving}
          primaryBusyLabel="Saving…"
          formId={formId}
        />
      }
    >
      <ModalForm id={formId} onSubmit={submit} disabled={saving}>
        <SaveFailure what="reach rule" message={failure} />
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-subnet`}>
            Subnet
          </label>
          <input
            {...field('subnet')}
            className="form-input"
            value={subnet}
            maxLength={200}
            placeholder="192.0.2.0/24"
            onChange={(e) => {
              setSubnet(e.target.value);
              clearError('subnet');
            }}
          />
          <div className="form-help">A network in CIDR form. The rule covers every range inside it.</div>
          <FieldError id={`${id}-subnet-error`}>{errors.subnet}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-site_key`}>
            Site
          </label>
          <select
            {...field('site_key')}
            className="form-select"
            value={siteKey}
            onChange={(e) => {
              setSiteKey(e.target.value);
              clearError('site_key');
            }}
          >
            <option value="">{EVERY_SITE}</option>
            {options.filter((o) => !isCloudKey(o.value)).map(optionElement)}
            {cloudOptions.length > 0 && <optgroup label={CLOUD_GROUP}>{cloudOptions.map(optionElement)}</optgroup>}
          </select>
          <div className="form-help">
            {sitesState === 'loading' && 'Loading the sites… '}
            {sitesState === 'failed' && 'The sites could not be loaded; only Every site is offered. '}
            Every site makes the rule the template default; a site or cloud network makes it that one&apos;s exception.
          </div>
          <FieldError id={`${id}-site_key-error`}>{errors.site_key || errors.site_label}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-reach`}>
            Reach
          </label>
          <select
            {...field('reach')}
            className="form-select"
            value={reach}
            onChange={(e) => {
              setReach(e.target.value as RuleReach);
              clearError('reach');
            }}
          >
            {REACH_ORDER.map((r) => (
              <option key={r} value={r}>
                {REACH_LABELS[r]}
              </option>
            ))}
          </select>
          <div className="form-help">{REACH_TITLES[reach]}.</div>
          <FieldError id={`${id}-reach-error`}>{errors.reach}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-note`}>
            Note (optional)
          </label>
          <input
            {...field('note')}
            className="form-input"
            value={note}
            maxLength={NOTE_MAX}
            onChange={(e) => {
              setNote(e.target.value);
              clearError('note');
            }}
          />
          <FieldError id={`${id}-note-error`}>{errors.note}</FieldError>
        </div>
      </ModalForm>
    </Modal>
  );
}

/** Reach rules: a range routed or local, for every site or as one site's exception. */
export function ReachRulesTab() {
  const isAdmin = useIsAdmin();
  const rulesQ = useReachRules();
  // Only the add / edit form picks a site.
  const sitesQ = useReachRuleSites(isAdmin);
  const remove = useDeleteReachRule();
  const confirmDelete = useConfirmDelete();
  const deleting = usePendingKeys<number>();
  const [editing, setEditing] = useState<ReachRule | 'new' | null>(null);
  const rows = useMemo(() => [...(rulesQ.data ?? [])].sort(compareRules), [rulesQ.data]);
  const sitesState = sitesQ.isError ? 'failed' : sitesQ.isPending ? 'loading' : 'ready';

  const addButton = isAdmin && (
    <button type="button" className="btn btn-sm btn-primary" onClick={() => setEditing('new')}>
      Add reach rule
    </button>
  );

  return (
    <div className="card" style={{ marginBottom: '1rem' }}>
      <CardHeader
        title="Reach rules"
        sub={rulesQ.data && `${rows.length.toLocaleString()} ${rows.length === 1 ? 'rule' : 'rules'}`}
        actions={addButton || undefined}
      />
      <p className="text-muted" style={{ margin: '0 0 0.75rem', fontSize: '0.9em' }}>
        A rule sets whether a range is routed across the network or stays local at a site or cloud network, for the sources that
        don&apos;t report it; a platform&apos;s own VPN settings win. A rule for every site is the template default, a
        rule naming a site is that site&apos;s exception, and a rule on a larger range covers every range inside
        it. <GuideLink guide="IPAM#reach-rules" />
      </p>
      <CatalogueBody
        query={rulesQ}
        what="reach rules"
        rows={rows}
        empty={<EmptyState compact message="No reach rules yet." action={addButton || undefined} />}
      >
        <DataTable compact aria-label="Reach rules">
          <thead>
            <tr>
              <th>Subnet</th>
              <th>Site</th>
              <th>Reach</th>
              <th>Note</th>
              {isAdmin && <th style={{ textAlign: 'right' }}>Actions</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map((rule) => (
              <tr key={rule.id}>
                <td>{rule.subnet}</td>
                <td>{rule.site_key ? siteName(rule) : <span className="text-muted">{EVERY_SITE}</span>}</td>
                <td>
                  <Badge size="sm" tone={rule.reach === 'routed' ? 'info' : 'neutral'} title={REACH_TITLES[rule.reach]}>
                    {REACH_LABELS[rule.reach] ?? rule.reach}
                  </Badge>
                </td>
                <td>{rule.note || <Dash />}</td>
                {isAdmin && (
                  <td style={{ textAlign: 'right' }}>
                    <RowActions
                      label={`reach rule ${ruleName(rule)}`}
                      onEdit={() => setEditing(rule)}
                      onDelete={() =>
                        void deleting.run(rule.id, () =>
                          confirmDelete('reach rule', ruleName(rule), () => remove.mutateAsync(rule.id)),
                        )
                      }
                      deleting={deleting.isPending(rule.id)}
                    />
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </DataTable>
      </CatalogueBody>
      {editing && (
        <ReachRuleModal
          key={editing === 'new' ? 'new' : editing.id}
          rule={editing === 'new' ? null : editing}
          sites={sitesQ.data ?? []}
          sitesState={sitesState}
          onClose={() => setEditing(null)}
        />
      )}
    </div>
  );
}
