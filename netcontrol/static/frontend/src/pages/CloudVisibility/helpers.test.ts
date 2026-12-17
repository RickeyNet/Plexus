import { describe, expect, it } from 'vitest';

import {
  addProviderFromSearch,
  discoverOutcome,
  indexConnectionsByUid,
  isPublicRule,
  liveMissingDependencies,
  liveUnavailableReason,
  policyRuleKeys,
  providerFullLabel,
  pullOutcome,
  skippedNote,
  topologyConnectionLabel,
  topologyResourceTypeLabel,
} from './helpers';

describe('indexConnectionsByUid', () => {
  const a = { id: 1, source_resource_uid: 'rtb-1', target_resource_uid: 'igw-1' };
  const b = { id: 2, source_resource_uid: 'rtb-1', target_resource_uid: 'tgw-1' };
  const c = { id: 3, source_resource_uid: 'vpc-1', target_resource_uid: 'rtb-1' };
  const d = { id: 4 };

  it('lists the connections of each uid by source and by target, in order', () => {
    const { bySource, byTarget } = indexConnectionsByUid([a, b, c, d]);
    expect(bySource.get('rtb-1')).toEqual([a, b]);
    expect(byTarget.get('rtb-1')).toEqual([c]);
    expect(bySource.get('igw-1')).toBeUndefined();
    // A missing uid is indexed under '', as the per-row comparison it replaces matched it.
    expect(bySource.get('')).toEqual([d]);
    expect(byTarget.get('')).toEqual([d]);
  });

  it('is empty for no connections', () => {
    const { bySource, byTarget } = indexConnectionsByUid([]);
    expect(bySource.size).toBe(0);
    expect(byTarget.size).toBe(0);
  });
});

describe('addProviderFromSearch', () => {
  const offered = ['aws', 'azure', 'gcp'];

  it('names the offered provider an Add Source link asks for', () => {
    expect(addProviderFromSearch('?add=azure', offered)).toBe('azure');
    expect(addProviderFromSearch('?add=GCP&tab=accounts', offered)).toBe('gcp');
  });

  it('is null without the parameter or for a provider not offered', () => {
    expect(addProviderFromSearch('', offered)).toBeNull();
    expect(addProviderFromSearch('?add=', offered)).toBeNull();
    expect(addProviderFromSearch('?add=oracle', offered)).toBeNull();
    expect(addProviderFromSearch('?add=azure', ['aws'])).toBeNull();
  });
});

describe('providerFullLabel', () => {
  it('adds the short label after the full name', () => {
    expect(providerFullLabel('azure')).toBe('Microsoft Azure (Azure)');
    expect(providerFullLabel('AWS')).toBe('Amazon Web Services (AWS)');
  });

  it('is just the label when the full name is the same', () => {
    expect(providerFullLabel('oracle')).toBe('oracle');
  });
});

describe('pullOutcome', () => {
  it('reports what was ingested', () => {
    expect(pullOutcome('Flow pull', { ok: true, ingested: 1200 })).toEqual({
      kind: 'success',
      text: `Flow pull complete: ${(1200).toLocaleString()} ingested`,
    });
    expect(pullOutcome('Prod: VPC Flow Logs pull', { total_ingested: 5 }, (n) => `Prod: ${n} VPC Flow Logs records ingested`)).toEqual({
      kind: 'success',
      text: 'Prod: 5 VPC Flow Logs records ingested',
    });
  });

  it('treats ok: false as an error', () => {
    expect(pullOutcome('Traffic pull', { ok: false, ingested: 0 })).toEqual({
      kind: 'error',
      text: 'Traffic pull finished with unknown error(s); ingested 0. ',
    });
  });

  it('treats a list of errors as an error, naming the first three', () => {
    const outcome = pullOutcome('Flow pull', { ok: true, ingested: 3, errors: ['a', 'b', 'c', 'd'] }, () => 'unused');
    expect(outcome).toEqual({ kind: 'error', text: 'Flow pull finished with 4 error(s); ingested 3. a | b | c' });
  });
});

describe('topologyResourceTypeLabel', () => {
  it('uses the provider name of the construct', () => {
    expect(topologyResourceTypeLabel('vpc', 'gcp')).toBe('VPC network');
    expect(topologyResourceTypeLabel('vpc', 'aws')).toBe('VPC');
    expect(topologyResourceTypeLabel('instance', 'azure')).toBe('Virtual machine');
    expect(topologyResourceTypeLabel('instance', 'aws')).toBe('EC2 instance');
    expect(topologyResourceTypeLabel('instance', 'gcp')).toBe('Compute Engine instance');
    expect(topologyResourceTypeLabel('vm', 'azure')).toBe('Virtual machine');
    expect(topologyResourceTypeLabel('network_security_group', 'azure')).toBe('Network security group');
    expect(topologyResourceTypeLabel('collection_warning', 'aws')).toBe('Collection warning');
  });

  it('falls back to the type in words', () => {
    expect(topologyResourceTypeLabel('private_link_service', 'azure')).toBe('Private Link Service');
  });
});

describe('topologyConnectionLabel', () => {
  it('names connections the way the provider does', () => {
    expect(topologyConnectionLabel('vpn', 'aws')).toBe('VPN');
    expect(topologyConnectionLabel('vnet_peering', 'azure')).toBe('VNet peering');
    expect(topologyConnectionLabel('peering', 'azure')).toBe('VNet peering');
    expect(topologyConnectionLabel('vpn_tunnel', 'gcp')).toBe('HA VPN tunnel');
    expect(topologyConnectionLabel('vpn_tunnel', 'aws')).toBe('VPN tunnel');
  });

  it('says what a route table is attached to', () => {
    expect(topologyConnectionLabel('route_table_association', 'azure', { subnet_name: 'web' })).toBe('Attached subnet');
    expect(topologyConnectionLabel('route_table_association', 'aws', {})).toBe('Attached network');
    expect(topologyConnectionLabel('route_table_association', 'aws')).toBe('Attached network');
  });
});

describe('liveUnavailableReason', () => {
  const providers = [
    { id: 'aws', live_supported: false, missing_dependencies: ['boto3'] },
    { id: 'azure', live_supported: false, missing_dependencies: ['azure-identity', 'azure-mgmt-network'] },
    { id: 'gcp', live_supported: true, missing_dependencies: [] },
  ];

  it('names the missing package and how to install it', () => {
    expect(liveUnavailableReason('aws', providers)).toBe(
      'Live reads need boto3 on the Plexus server. Install with: pip install -r requirements-cloud.txt',
    );
  });

  it('joins several missing packages', () => {
    expect(liveUnavailableReason('AZURE', providers)).toBe(
      'Live reads need azure-identity, azure-mgmt-network on the Plexus server. Install with: pip install -r requirements-cloud.txt',
    );
    expect(liveMissingDependencies('azure', providers)).toEqual(['azure-identity', 'azure-mgmt-network']);
  });

  it('does not block when live reads are supported', () => {
    expect(liveUnavailableReason('gcp', providers)).toBeNull();
    expect(liveMissingDependencies('gcp', providers)).toEqual([]);
  });

  it('does not block an unknown provider or before capabilities load', () => {
    expect(liveUnavailableReason('oci', providers)).toBeNull();
    expect(liveUnavailableReason('aws', [])).toBeNull();
    expect(liveUnavailableReason('aws', [{ id: 'aws' }])).toBeNull();
  });

  it('still explains when no package is named', () => {
    expect(liveUnavailableReason('aws', [{ id: 'aws', live_supported: false }])).toBe(
      'Live reads are not available on the Plexus server. Install with: pip install -r requirements-cloud.txt',
    );
  });
});

describe('discoverOutcome', () => {
  const summary = { ok: true, resources: 42, connections: 61, hybrid_links: 0, policy_rules: 3 };

  it('states what was found and where', () => {
    expect(discoverOutcome('Test AWS', { ok: true, summary }, 'us-east-1, eu-west-1')).toEqual({
      kind: 'success',
      text: 'Test AWS: discovery completed, 42 resources and 61 connections (us-east-1, eu-west-1)',
    });
    expect(discoverOutcome('Prod Azure', { ok: true, summary: { resources: 1, connections: 1 } }, null)).toEqual({
      kind: 'success',
      text: 'Prod Azure: discovery completed, 1 resource and 1 connection',
    });
    expect(discoverOutcome('Big', { ok: true, summary: { resources: 1200 } }, null).text).toBe(
      `Big: discovery completed, ${(1200).toLocaleString()} resources and 0 connections`,
    );
  });

  it('reports a run that found nothing as an error, naming the regions', () => {
    expect(discoverOutcome('Test AWS', { ok: true, summary: { resources: 0, connections: 0 } }, 'us-east-1')).toEqual({
      kind: 'error',
      text: "Test AWS: discovery completed but found no resources in us-east-1. Check the region scope and the credentials' permissions.",
    });
  });

  it('reports a run that found nothing without regions for providers that have none', () => {
    expect(discoverOutcome('Prod GCP', { ok: true, summary: { resources: 0 } }, null)).toEqual({
      kind: 'error',
      text: "Prod GCP: discovery completed but found no resources. Check the credentials' permissions.",
    });
  });

  it('falls back to the server message without a summary', () => {
    expect(discoverOutcome('Test AWS', { ok: true, message: 'Live provider discovery snapshot refreshed' }, 'us-east-1')).toEqual({
      kind: 'success',
      text: 'Test AWS: Live provider discovery snapshot refreshed',
    });
    expect(discoverOutcome('Test AWS', { ok: true, summary: null }, null)).toEqual({
      kind: 'success',
      text: 'Test AWS: Discovery completed',
    });
  });

  it('names the sections a run skipped for missing permissions', () => {
    const note = 'Collected with 2 sections skipped for missing permissions: kafka:ListClustersV2, rds:DescribeDBInstances.';
    const result = { ok: true, summary, message: `Live provider discovery snapshot refreshed. ${note}` };
    expect(discoverOutcome('Test AWS', result, 'us-east-1')).toEqual({
      kind: 'success',
      text: `Test AWS: discovery completed, 42 resources and 61 connections (us-east-1). ${note}`,
    });
    expect(skippedNote(result.message)).toBe(note);
    expect(skippedNote('Live provider discovery snapshot refreshed')).toBe('');
    expect(skippedNote(null)).toBe('');
  });
});

describe('topologyResourceTypeLabel of AWS services', () => {
  it('names the services whose endpoints are collected', () => {
    expect(topologyResourceTypeLabel('rds_db_cluster', 'aws')).toBe('RDS DB cluster');
    expect(topologyResourceTypeLabel('redshift_serverless_workgroup', 'aws')).toBe('Redshift Serverless workgroup');
    expect(topologyResourceTypeLabel('redshift_vpc_endpoint', 'aws')).toBe('Redshift-managed VPC endpoint');
    expect(topologyResourceTypeLabel('vpc_endpoint', 'aws')).toBe('VPC endpoint');
  });

  it('names the GCP load balancer and Private Service Connect records', () => {
    expect(topologyResourceTypeLabel('load_balancer', 'gcp')).toBe('Load balancer');
    expect(topologyResourceTypeLabel('psc_endpoint', 'gcp')).toBe('Private Service Connect endpoint');
    expect(topologyResourceTypeLabel('service_attachment', 'gcp')).toBe('Service attachment');
  });
});

describe('isPublicRule', () => {
  it('flags inbound from anywhere and outbound to anywhere', () => {
    expect(isPublicRule({ direction: 'inbound', source_selector: '0.0.0.0/0' })).toBe(true);
    expect(isPublicRule({ direction: 'Inbound', source_selector: '::/0' })).toBe(true);
    expect(isPublicRule({ direction: 'inbound', source_selector: 'Any' })).toBe(true);
    expect(isPublicRule({ direction: 'outbound', destination_selector: '192.0.2.0/24, 0.0.0.0/0' })).toBe(true);
  });

  it('ignores the selector on the other side and scoped ranges', () => {
    expect(isPublicRule({ direction: 'inbound', source_selector: '198.51.100.0/24', destination_selector: '0.0.0.0/0' })).toBe(false);
    expect(isPublicRule({ direction: 'outbound', source_selector: '0.0.0.0/0', destination_selector: '2001:db8::/32' })).toBe(false);
    expect(isPublicRule({ source_selector: '0.0.0.0/0' })).toBe(false);
  });
});

describe('policyRuleKeys', () => {
  it('keys by resource and rule uid, falling back to name, direction and priority', () => {
    expect(
      policyRuleKeys([
        { resource_uid: 'res-a', rule_uid: 'r1' },
        { resource_uid: 'res-b', rule_uid: 'r1' },
        { resource_uid: 'res-c', rule_name: 'allow-web', direction: 'inbound', priority: 100 },
      ]),
    ).toEqual(['res-a:r1', 'res-b:r1', 'res-c:allow-web|inbound|100']);
  });

  it('keeps keys unique when two rows share one', () => {
    expect(policyRuleKeys([{ rule_uid: 'r1' }, { rule_uid: 'r1' }, { rule_uid: 'r1' }])).toEqual([':r1', ':r1#1', ':r1#2']);
  });
});
