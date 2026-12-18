// The words the Cloud Visibility pages use for each provider, so that an
// Azure subscription is never called an account or a VNet a VPC.

export interface CloudProviderTerms {
  id: string;
  label: string;
  fullName: string;
  /** The thing one entry is: 'account', 'subscription' or 'project'. */
  scope: string;
  scopePlural: string;
  /** With the provider: 'AWS account', 'Azure subscription', 'GCP project'. */
  scopeTitle: string;
  scopeTitlePlural: string;
  /** Same as the account form's identifierLabel. */
  identifierLabel: string;
  network: string;
  networks: string;
  /** What the Regions cell says when nothing restricts discovery. */
  wholeScope: string;
  flowLogs: string;
  flowSource: string;
  metricsSource: string;
  policy: string;
  policyShort: string;
  compute: string;
  api: string;
  /** Drawn on the Topology map by netcontrol/integrations/{aws,azure,gcp}. */
  onTopologyMap: boolean;
}

const AWS: CloudProviderTerms = {
  id: 'aws',
  label: 'AWS',
  fullName: 'Amazon Web Services',
  scope: 'account',
  scopePlural: 'accounts',
  scopeTitle: 'AWS account',
  scopeTitlePlural: 'AWS accounts',
  identifierLabel: 'AWS account ID',
  network: 'VPC',
  networks: 'VPCs',
  wholeScope: 'All regions',
  flowLogs: 'VPC Flow Logs',
  flowSource: 'CloudWatch Logs',
  metricsSource: 'CloudWatch',
  policy: 'security groups and network ACLs',
  policyShort: 'Security groups',
  compute: 'EC2 instance',
  api: 'the AWS APIs',
  onTopologyMap: true,
};

const AZURE: CloudProviderTerms = {
  id: 'azure',
  label: 'Azure',
  fullName: 'Microsoft Azure',
  scope: 'subscription',
  scopePlural: 'subscriptions',
  scopeTitle: 'Azure subscription',
  scopeTitlePlural: 'Azure subscriptions',
  identifierLabel: 'Subscription ID',
  network: 'VNet',
  networks: 'VNets',
  wholeScope: 'Whole subscription',
  flowLogs: 'VNet flow logs',
  flowSource: 'a storage account',
  metricsSource: 'Azure Monitor',
  policy: 'network security groups',
  policyShort: 'NSGs',
  compute: 'virtual machine',
  api: 'Azure Resource Manager',
  onTopologyMap: true,
};

const GCP: CloudProviderTerms = {
  id: 'gcp',
  label: 'GCP',
  fullName: 'Google Cloud Platform',
  scope: 'project',
  scopePlural: 'projects',
  scopeTitle: 'GCP project',
  scopeTitlePlural: 'GCP projects',
  identifierLabel: 'Project ID',
  network: 'VPC network',
  networks: 'VPC networks',
  wholeScope: 'Whole project',
  flowLogs: 'VPC Flow Logs',
  flowSource: 'Cloud Logging',
  metricsSource: 'Cloud Monitoring',
  policy: 'firewall rules',
  policyShort: 'Firewall rules',
  compute: 'Compute Engine instance',
  api: 'the Google Cloud APIs',
  onTopologyMap: true,
};

/** For a view that mixes providers ("All Providers"). */
export const ANY_CLOUD_TERMS: CloudProviderTerms = {
  id: '',
  label: 'Cloud',
  fullName: 'Cloud',
  scope: 'account',
  scopePlural: 'accounts',
  scopeTitle: 'cloud account',
  scopeTitlePlural: 'cloud accounts',
  identifierLabel: 'Account / subscription / project ID',
  network: 'cloud network',
  networks: 'VPCs and VNets',
  wholeScope: 'All regions',
  flowLogs: 'flow logs',
  flowSource: 'the provider',
  metricsSource: 'the provider',
  policy: 'security groups, NSGs and firewall rules',
  policyShort: 'Security rules',
  compute: 'instance',
  api: 'the provider APIs',
  onTopologyMap: false,
};

function genericTerms(id: string): CloudProviderTerms {
  return {
    id,
    label: id,
    fullName: id,
    scope: 'account',
    scopePlural: 'accounts',
    scopeTitle: `${id} account`,
    scopeTitlePlural: `${id} accounts`,
    identifierLabel: 'Account / Subscription / Project',
    network: 'network',
    networks: 'networks',
    wholeScope: 'Whole account',
    flowLogs: 'flow logs',
    flowSource: 'the provider',
    metricsSource: 'the provider',
    policy: 'network policies',
    policyShort: 'Network policies',
    compute: 'instance',
    api: `the ${id} APIs`,
    onTopologyMap: false,
  };
}

const BY_ID: Record<string, CloudProviderTerms> = { aws: AWS, azure: AZURE, gcp: GCP };

export function cloudProviderTerms(provider?: string | null): CloudProviderTerms {
  const raw = String(provider ?? '').trim();
  return BY_ID[raw.toLowerCase()] ?? genericTerms(raw);
}

/** ANY_CLOUD_TERMS when no single provider is selected. */
export function cloudTerms(provider?: string | null): CloudProviderTerms {
  const id = String(provider ?? '').trim().toLowerCase();
  return !id || id === 'all' ? ANY_CLOUD_TERMS : cloudProviderTerms(id);
}

export function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** A snake_case name in title case: "private_link_service" reads "Private Link Service". */
export function topologyLabel(value: unknown): string {
  const normalized = String(value ?? '').trim();
  if (!normalized) return '';
  return normalized
    .split('_')
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

const RESOURCE_TYPE_LABELS: Record<string, string> = {
  vnet: 'VNet',
  subnet: 'Subnet',
  vm: 'Virtual machine',
  route_table: 'Route table',
  route_entry: 'Route entry',
  transit_gateway: 'Transit Gateway',
  transit_gateway_route_table: 'Transit Gateway route table',
  direct_connect: 'Direct Connect',
  direct_connect_gateway: 'Direct Connect gateway',
  internet_gateway: 'Internet gateway',
  nat_gateway: 'NAT gateway',
  vpn_gateway: 'Virtual private gateway',
  vpn_connection: 'Site-to-site VPN',
  customer_gateway: 'Customer gateway',
  expressroute: 'ExpressRoute',
  virtual_network_gateway: 'Virtual network gateway',
  local_network_gateway: 'Local network gateway',
  azure_firewall: 'Azure Firewall',
  cloud_router: 'Cloud Router',
  ha_vpn_gateway: 'HA VPN gateway',
  vpn_tunnel: 'VPN tunnel',
  security_group: 'Security group',
  network_acl: 'Network ACL',
  network_security_group: 'Network security group',
  firewall_rule: 'Firewall rule',
  firewall_policy: 'Firewall policy',
  public_ip: 'Public IP',
  network_interface: 'Network interface',
  fsx_file_system: 'FSx file system',
  fsx_storage_virtual_machine: 'FSx storage virtual machine',
  rds_db_instance: 'RDS DB instance',
  rds_db_cluster: 'RDS DB cluster',
  rds_db_proxy: 'RDS proxy',
  load_balancer: 'Load balancer',
  vpc_endpoint: 'VPC endpoint',
  efs_file_system: 'EFS file system',
  elasticache_replication_group: 'ElastiCache replication group',
  elasticache_cache_cluster: 'ElastiCache cluster',
  elasticache_serverless_cache: 'ElastiCache serverless cache',
  opensearch_domain: 'OpenSearch domain',
  msk_cluster: 'MSK cluster',
  redshift_cluster: 'Redshift cluster',
  redshift_serverless_workgroup: 'Redshift Serverless workgroup',
  redshift_vpc_endpoint: 'Redshift-managed VPC endpoint',
  psc_endpoint: 'Private Service Connect endpoint',
  service_attachment: 'Service attachment',
  dns_zone: 'DNS zone',
  dns_record: 'DNS record',
  collection_warning: 'Collection warning',
};

/** A resource type as the provider names it. */
export function topologyResourceTypeLabel(t: string | undefined, provider?: string | null): string {
  const n = String(t ?? '').toLowerCase();
  const pk = String(provider ?? '').toLowerCase();
  if (n === 'vpc') return pk === 'gcp' ? 'VPC network' : 'VPC';
  if (n === 'instance') {
    if (pk === 'aws' || pk === 'azure' || pk === 'gcp') return capitalize(cloudProviderTerms(pk).compute);
    return 'Instance';
  }
  if (n === 'interconnect_attachment') return pk === 'gcp' ? 'Interconnect attachment' : 'Interconnect';
  if (n === 'internet_gateway' && pk === 'gcp') return 'Default internet gateway';
  return RESOURCE_TYPE_LABELS[n] ?? topologyLabel(n || t || 'resource');
}

/**
 * The generic resource types in the short words a sentence uses ("AWS
 * instance web-01"); every other type reads as the provider names it
 * (`topologyResourceTypeLabel`).
 */
const RESOURCE_WORDS: Record<string, string> = {
  vpc: 'VPC',
  vnet: 'VNet',
  subnet: 'subnet',
  instance: 'instance',
  vm: 'VM',
  network_interface: 'network interface',
  load_balancer: 'load balancer',
  azure_firewall: 'Firewall',
  private_endpoint: 'private endpoint',
};

/**
 * A cloud resource in words: its provider, its type and its name, such as
 * "AWS instance web-01", "Azure VM app-01", "GCP subnet db" or "AWS MSK
 * cluster events" ("Cloud" when the provider is not known).
 */
export function cloudResourceWords(
  provider: string | null | undefined,
  resourceType: string | null | undefined,
  name?: string | null,
): string {
  const type = String(resourceType ?? '').trim().toLowerCase();
  const kind = type ? (RESOURCE_WORDS[type] ?? topologyResourceTypeLabel(type, provider)) : '';
  const words = [cloudProviderTerms(provider).label || 'Cloud', kind, String(name ?? '').trim()];
  return words.filter(Boolean).join(' ');
}
