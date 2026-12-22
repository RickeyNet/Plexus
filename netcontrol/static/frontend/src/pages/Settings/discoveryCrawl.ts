import type { CrawlConfig, CrawlFind, CrawlSettingsBody, CrawlStatus } from '@/api/discoveryCrawl';

/** The settings form's values from the saved setting: seed devices by name. */
export function crawlDraft(config: CrawlConfig): CrawlSettingsBody {
  return {
    enabled: config.enabled,
    interval_hours: config.interval_hours,
    seed_hosts: config.seed_hosts.map((h) => h.hostname || h.ip_address),
    seed_group_ids: [...config.seed_group_ids],
    max_hops: config.max_hops,
    address_ranges: [...config.address_ranges],
    max_devices: config.max_devices,
  };
}

/** One line on the last crawl ('' before the first one). */
export function crawlSummaryText(status: CrawlStatus): string {
  if (status.running) return 'A crawl is running…';
  if (!status.finished_at) return '';
  if (status.ok === false) return status.error || 'The last crawl failed.';
  const parts = [
    `Walked ${status.walked ?? 0} device${status.walked === 1 ? '' : 's'}`,
    `found ${status.found ?? 0} outside the inventory (${status.new ?? 0} new)`,
  ];
  if (status.no_answer) parts.push(`${status.no_answer} did not answer SNMP`);
  if (status.out_of_range) parts.push(`${status.out_of_range} neighbor(s) outside the address ranges`);
  if (status.no_address) parts.push(`${status.no_address} neighbor(s) without an address`);
  let text = parts.join(', ') + '.';
  if (status.no_ranges) text += ' Add an address range: without one the crawl stops at its seeds.';
  if (!status.seeds) text += ' No seed device has SNMP and a confirmed address.';
  if (status.device_limit_reached) text += ' The device limit stopped the crawl early.';
  return text;
}

/** How the crawl got on with a find over SNMP. */
export function snmpAnsweredLabel(find: CrawlFind): string {
  if (find.snmp_answered === 1) return 'Answered';
  if (find.snmp_answered === 0) return 'No answer';
  return 'Not walked';
}
