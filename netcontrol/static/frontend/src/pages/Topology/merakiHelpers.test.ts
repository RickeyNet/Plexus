import { describe, expect, it } from "vitest";

import {
  isInventoryCollectionResult,
  type DetailSection,
  type InventoryCollectionResult,
  type MerakiBuildJob,
  type MerakiBuildResult,
  type MerakiNodeDetails,
  type TopologySource,
} from "@/api/meraki";
import { formatBackendDateTime } from "@/lib/datetime";

import {
  APPGATE_OPTION_TOGGLES,
  CATO_OPTION_TOGGLES,
  FALLBACK_APPGATE_OPTIONS,
  FALLBACK_CATO_OPTIONS,
  FALLBACK_FMC_OPTIONS,
  FMC_OPTION_TOGGLES,
  FALLBACK_OPNSENSE_OPTIONS,
  FALLBACK_PANORAMA_OPTIONS,
  OPNSENSE_OPTION_TOGGLES,
  OPNSENSE_URL_PLACEHOLDER,
  PANORAMA_OPTION_TOGGLES,
  collectionProgressCards,
  defaultCollectCredential,
  describeInventoryResult,
  describeNextCollection,
  describeProgress,
  SETTINGS_SERVICE_CREDENTIAL,
  merakiViewSections,
  merakiViewsWithData,
  searchTerms,
  sectionsMatch,
  sourceTypeLabel,
} from "./merakiHelpers";

function table(title: string, rows: string[][] = [["a"]]): DetailSection {
  return { title, kind: "table", columns: ["c"], rows };
}

function details(part: Partial<MerakiNodeDetails>): MerakiNodeDetails {
  return {
    sections: [],
    site_sections: [],
    site_addressing: [],
    ...part,
  } as MerakiNodeDetails;
}

describe("meraki detail tabs", () => {
  it("offers only the tabs that have data, in display order", () => {
    const ap = details({
      sections: [
        table("Overview"),
        table("Neighbors (LLDP/CDP)"),
        table("Clients (MAC/ARP)"),
      ],
      site_addressing: [table("VLANs")],
    });
    expect(merakiViewsWithData(ap)).toEqual([
      "meraki",
      "interfaces",
      "vlans",
      "mac",
    ]);
  });

  it("spreads an appliance and its site configuration over the category tabs", () => {
    const mx = details({
      sections: [table("Overview"), table("WAN uplinks")],
      site_sections: [
        table("Site overview"),
        table("VLANs"),
        table("Effective routes (derived)"),
        table("VPN peers"),
        table("Layer 3 firewall rules"),
        table("Wireless SSIDs"),
      ],
      site_addressing: [table("VLANs")],
    });
    expect(merakiViewsWithData(mx)).toEqual([
      "meraki",
      "interfaces",
      "vlans",
      "routing",
      "vpn",
      "firewall",
      "wireless",
    ]);
    // The site's VLANs are listed once, not again from site_addressing.
    expect(
      merakiViewSections(mx, "vlans").siteSections.map((s) => s.title),
    ).toEqual(["VLANs"]);
  });

  it("keeps sections no tab claims on the device tab", () => {
    const node = details({
      sections: [table("Something new"), table("Switch ports")],
    });
    expect(
      merakiViewSections(node, "meraki").sections.map((s) => s.title),
    ).toEqual(["Something new"]);
  });

  it("finds the sections matching the map search", () => {
    const sections = [table("VLANs", [["10", "Data", "10.0.10.0/24"]])];
    expect(sectionsMatch(sections, searchTerms(" data 10.0.10 "))).toBe(true);
    expect(sectionsMatch(sections, searchTerms("voice"))).toBe(false);
    expect(sectionsMatch(sections, [])).toBe(false);
  });

  it("searches a pasted URL, UNC path or NFS mount by its host", () => {
    const host = "svm-0123.fs-0123.fsx.example.com";
    for (const pasted of [
      `https://${host.toUpperCase()}:443/share/path?x=1`,
      `nfs://${host}/vol1`,
      `smb://user@${host}/share`,
      `\\\\${host}\\share\\dir`,
      `//${host}/share`,
      `${host}:/fsx`,
      `https://${host}./`,
    ]) {
      expect(searchTerms(pasted), pasted).toEqual([host]);
    }
    expect(searchTerms("https://[2001:db8::1]:8443/")).toEqual(["2001:db8::1"]);
    expect(searchTerms("http://192.0.2.10:8080/x")).toEqual(["192.0.2.10"]);
    // Addresses, networks and names are searched as typed.
    expect(searchTerms("2001:db8::/32 192.0.2.0/24 core-files fe80::1")).toEqual([
      "2001:db8::/32",
      "192.0.2.0/24",
      "core-files",
      "fe80::1",
    ]);
    expect(searchTerms("https://")).toEqual([]);
  });

  it("searches a host:port endpoint or a JDBC URL by its host", () => {
    const host = "dw-1.c0re0example.us-east-1.redshift.amazonaws.com";
    for (const pasted of [
      `${host}:5439`,
      `${host.toUpperCase()}:5439/dev`,
      `jdbc:redshift://${host}:5439/dev`,
      `jdbc:postgresql://${host}:5432/orders?ssl=true`,
      `postgresql://app@${host}:5432/orders`,
    ]) {
      expect(searchTerms(pasted), pasted).toEqual([host]);
    }
    expect(searchTerms("192.0.2.10:443")).toEqual(["192.0.2.10"]);
    // MAC addresses, IPv6 addresses, interfaces and plain names stay as typed.
    expect(searchTerms("00:11:22:aa:bb:cc 2001:db8::5 fe80::1%eth0 gi1/0/1 vlan:10 core-db")).toEqual([
      "00:11:22:aa:bb:cc",
      "2001:db8::5",
      "fe80::1%eth0",
      "gi1/0/1",
      "vlan:10",
      "core-db",
    ]);
  });
});

describe("cato detail tabs", () => {
  it("files Socket and site sections under the shared tabs", () => {
    const socket = details({
      sections: [table("Overview"), table("WAN links")],
      site_sections: [
        table("Site overview"),
        table("Network ranges"),
        table("Site interfaces"),
        table("IPsec tunnel"),
      ],
    });
    expect(merakiViewsWithData(socket)).toEqual([
      "meraki",
      "interfaces",
      "vlans",
      "vpn",
    ]);
    expect(
      merakiViewSections(socket, "vlans").siteSections.map((s) => s.title),
    ).toEqual(["Network ranges"]);
    expect(
      merakiViewSections(socket, "interfaces").sections.map((s) => s.title),
    ).toEqual(["WAN links"]);
  });
});

describe("fmc detail tabs", () => {
  it("files remote access VPN headend and policy sections under the shared tabs", () => {
    const ftd = details({
      sections: [table("Overview"), table("FTD interfaces")],
      site_sections: [
        table("Remote access VPN"),
        table("Connection profiles"),
        table("VPN address pools"),
        table("Access interfaces"),
      ],
    });
    expect(merakiViewsWithData(ftd)).toEqual([
      "meraki",
      "interfaces",
      "vlans",
      "vpn",
    ]);
    expect(
      merakiViewSections(ftd, "vlans").siteSections.map((s) => s.title),
    ).toEqual(["VPN address pools"]);
    expect(
      merakiViewSections(ftd, "vpn").siteSections.map((s) => s.title),
    ).toEqual([
      "Remote access VPN",
      "Connection profiles",
      "Access interfaces",
    ]);
    // Every other device of the site sees the pools too.
    const users = details({
      sections: [table("Remote access users"), table("Connected users")],
      site_addressing: [table("VPN address pools")],
    });
    expect(merakiViewsWithData(users)).toEqual(["meraki", "vlans", "vpn"]);
  });

  it("files an FTD with routing, NAT, access control and site-to-site VPN under every tab", () => {
    const ftd = details({
      sections: [
        table("Overview"),
        table("FTD interfaces"),
        table("Connected subnets"),
        table("Static routes"),
        table("Virtual routers"),
        table("BGP"),
        table("BGP neighbors"),
        table("OSPF"),
        table("OSPF areas"),
        table("EIGRP"),
        table("Policy-based routes"),
        table("ECMP zones"),
        table("NAT rules"),
        table("Access control"),
        table("Access control rules"),
        {
          title: "Access control rules (note)",
          kind: "text",
          text: "Showing the first 1000 of 1500 rules",
        },
        table("Site-to-site VPN"),
        table("Health alerts"),
        table("Plexus inventory"),
      ],
    });
    expect(merakiViewsWithData(ftd)).toEqual([
      "meraki",
      "interfaces",
      "vlans",
      "routing",
      "vpn",
      "firewall",
    ]);
    expect(
      merakiViewSections(ftd, "vlans").sections.map((s) => s.title),
    ).toEqual(["Connected subnets"]);
    expect(
      merakiViewSections(ftd, "routing").sections.map((s) => s.title),
    ).toEqual([
      "Static routes",
      "Virtual routers",
      "BGP",
      "BGP neighbors",
      "OSPF",
      "OSPF areas",
      "EIGRP",
      "Policy-based routes",
      "ECMP zones",
    ]);
    expect(
      merakiViewSections(ftd, "firewall").sections.map((s) => s.title),
    ).toEqual([
      "NAT rules",
      "Access control",
      "Access control rules",
      "Access control rules (note)",
    ]);
    expect(merakiViewSections(ftd, "vpn").sections.map((s) => s.title)).toEqual(
      ["Site-to-site VPN"],
    );
    // Health alerts have no tab of their own; they stay on the summary.
    expect(
      merakiViewSections(ftd, "meraki").sections.map((s) => s.title),
    ).toEqual(["Overview", "Health alerts", "Plexus inventory"]);
  });
});

describe("fmc collection options", () => {
  it("offers a toggle for every boolean option, in the documented order", () => {
    expect(FMC_OPTION_TOGGLES.map((t) => t.label)).toEqual([
      "Every managed device",
      "Device interfaces",
      "Routing",
      "Site-to-site VPN",
      "NAT",
      "Access control policies",
      "Health",
      "Connected users",
      "Correlate with Plexus inventory",
    ]);
    const booleans = Object.entries(FALLBACK_FMC_OPTIONS)
      .filter(
        ([key, value]) => typeof value === "boolean" && key !== "verify_tls",
      )
      .map(([key]) => key)
      .sort();
    expect(FMC_OPTION_TOGGLES.map((t) => t.key).sort()).toEqual(booleans);
    expect(FMC_OPTION_TOGGLES.every((t) => t.hint.length > 0)).toBe(true);
  });

  it("collects everything by default", () => {
    expect(FMC_OPTION_TOGGLES.every((t) => FALLBACK_FMC_OPTIONS[t.key])).toBe(
      true,
    );
  });
});

describe("fmc progress", () => {
  const at = (phase: string) =>
    describeProgress({ progress: { phase } } as MerakiBuildJob).label;

  it("names every phase of an FMC collection", () => {
    expect(
      [
        "fmc login",
        "fmc devices",
        "fmc ha",
        "fmc objects",
        "fmc vpn policies",
        "fmc pools",
        "fmc interfaces",
        "fmc routing",
        "fmc nat",
        "fmc access policies",
        "fmc s2s vpn",
        "fmc health",
        "fmc sessions",
        "collected",
      ].map(at),
    ).toEqual([
      "Signing in to the FMC",
      "Reading managed devices",
      "Reading HA pairs and clusters",
      "Reading network objects and zones",
      "Reading remote access VPN policies",
      "Reading VPN address pools",
      "Reading device interfaces",
      "Reading routing",
      "Reading NAT policies",
      "Reading access control policies",
      "Reading site-to-site VPN",
      "Reading health and deployment status",
      "Reading connected users",
      "Collection finished",
    ]);
  });

  it("counts API calls when the collector reports them", () => {
    const job = {
      progress: { phase: "fmc routing", calls_done: 30, calls_total: 120 },
    } as MerakiBuildJob;
    expect(describeProgress(job)).toEqual({
      label: "Reading routing (30 of 120 API calls)",
      percent: 25,
    });
  });
});

describe("inventory collection progress", () => {
  it("counts devices and names the one just finished", () => {
    const job = {
      progress: {
        phase: "collecting",
        hosts_done: 3,
        hosts_total: 14,
        host: "LAB-Core-9500",
      },
    } as MerakiBuildJob;
    expect(describeProgress(job, "inventory")).toEqual({
      label:
        "Reading route tables and configurations (3 of 14 devices: LAB-Core-9500)",
      percent: 21,
    });
  });

  it("leaves out the hostname before the first device finishes", () => {
    const job = {
      progress: { phase: "collecting", hosts_done: 0, hosts_total: 4 },
    } as MerakiBuildJob;
    expect(describeProgress(job, "inventory")).toEqual({
      label: "Reading route tables and configurations (0 of 4 devices)",
      percent: 0,
    });
  });

  it("names the starting and saving phases of an inventory collection", () => {
    const at = (phase: string) =>
      describeProgress({ progress: { phase } } as MerakiBuildJob, "inventory")
        .label;
    expect(["starting", "collecting", "saving"].map(at)).toEqual([
      "Starting",
      "Reading route tables and configurations",
      "Saving route tables and configurations",
    ]);
  });

  it("keeps the organization build labels without the inventory source", () => {
    expect(
      describeProgress({ progress: { phase: "saving" } } as MerakiBuildJob)
        .label,
    ).toBe("Saving snapshot");
  });
});

describe("inventory collection result", () => {
  const result: InventoryCollectionResult = {
    hosts: 14,
    collected: 12,
    routes: 12,
    configs: 11,
    skipped: 0,
    errors: [],
    warning_count: 0,
    duration_seconds: 40,
  };

  it("summarises what was read", () => {
    expect(describeInventoryResult(result)).toBe(
      "Collected from 12 of 14 devices in 40s: 12 route tables, 11 configurations.",
    );
    expect(
      describeInventoryResult({
        ...result,
        hosts: 1,
        collected: 1,
        routes: 1,
        configs: 1,
      }),
    ).toBe(
      "Collected from 1 of 1 device in 40s: 1 route table, 1 configuration.",
    );
  });

  it("lists the VLAN, port, neighbor and MAC tables read, leaving out what no device gave", () => {
    expect(
      describeInventoryResult({
        ...result,
        vlans: 12,
        interfaces: 12,
        neighbors: 1,
        macs: 0,
      }),
    ).toBe(
      "Collected from 12 of 14 devices in 40s: 12 route tables, 11 configurations, 12 VLAN tables, 12 port tables, 1 neighbor table.",
    );
  });

  it("defaults the collection to the service credential Settings names, then the first service credential", () => {
    // An administrator sends the id; another user the Settings placeholder.
    expect(defaultCollectCredential(4, [4, 7], [12], true)).toBe("4");
    expect(defaultCollectCredential(4, [], [12], false)).toBe(
      SETTINGS_SERVICE_CREDENTIAL,
    );
    // Nothing named in Settings: the first service credential an administrator can see.
    expect(defaultCollectCredential(null, [7, 9], [12], true)).toBe("7");
    // Only then the user's own, and nothing at all otherwise.
    expect(defaultCollectCredential(null, [], [12, 13], true)).toBe("12");
    expect(defaultCollectCredential(undefined, [7], [12], false)).toBe("12");
    expect(defaultCollectCredential(null, [], [], false)).toBe("");
  });

  it("tells an inventory result from an organization build result", () => {
    const build: MerakiBuildResult = {
      snapshot_id: 3,
      summary: {},
      warning_count: 0,
      duration_seconds: 5,
    };
    expect(isInventoryCollectionResult(result)).toBe(true);
    expect(isInventoryCollectionResult(build)).toBe(false);
    expect(isInventoryCollectionResult(null)).toBe(false);
  });
});

describe("panorama detail tabs", () => {
  it("files a firewall with interfaces, routing, VPN, GlobalProtect and policy under every tab", () => {
    const fw = details({
      sections: [
        table("Overview"),
        table("Firewall interfaces"),
        table("Zones"),
        table("Connected subnets"),
        table("Virtual routers"),
        table("Static routes"),
        table("BGP"),
        table("OSPF"),
        table("Routing table"),
        table("BGP peers"),
        table("IKE gateways"),
        table("IPsec tunnels"),
        table("GlobalProtect gateways"),
        table("VPN address pools"),
        table("Connected users"),
        table("Security policy"),
        table("Security rules"),
        table("NAT rules"),
        table("Plexus inventory"),
      ],
    });
    expect(merakiViewsWithData(fw)).toEqual([
      "meraki",
      "interfaces",
      "vlans",
      "routing",
      "vpn",
      "firewall",
    ]);
    expect(
      merakiViewSections(fw, "interfaces").sections.map((s) => s.title),
    ).toEqual(["Firewall interfaces", "Zones"]);
    expect(
      merakiViewSections(fw, "vlans").sections.map((s) => s.title),
    ).toEqual(["Connected subnets", "VPN address pools"]);
    expect(
      merakiViewSections(fw, "routing").sections.map((s) => s.title),
    ).toEqual([
      "Virtual routers",
      "Static routes",
      "BGP",
      "OSPF",
      "Routing table",
      "BGP peers",
    ]);
    expect(merakiViewSections(fw, "vpn").sections.map((s) => s.title)).toEqual([
      "IKE gateways",
      "IPsec tunnels",
      "GlobalProtect gateways",
      "Connected users",
    ]);
    expect(
      merakiViewSections(fw, "firewall").sections.map((s) => s.title),
    ).toEqual(["Security policy", "Security rules", "NAT rules"]);
    expect(
      merakiViewSections(fw, "meraki").sections.map((s) => s.title),
    ).toEqual(["Overview", "Plexus inventory"]);
  });
});

describe("panorama collection options", () => {
  it("offers a toggle for every boolean option, in the documented order", () => {
    expect(PANORAMA_OPTION_TOGGLES.map((t) => t.label)).toEqual([
      "Interfaces",
      "Routing",
      "Security policies",
      "NAT",
      "Site-to-site VPN",
      "GlobalProtect",
      "Device state",
      "Correlate with Plexus inventory",
    ]);
    const booleans = Object.entries(FALLBACK_PANORAMA_OPTIONS)
      .filter(
        ([key, value]) => typeof value === "boolean" && key !== "verify_tls",
      )
      .map(([key]) => key)
      .sort();
    expect(PANORAMA_OPTION_TOGGLES.map((t) => t.key).sort()).toEqual(booleans);
    expect(PANORAMA_OPTION_TOGGLES.every((t) => t.hint.length > 0)).toBe(true);
  });

  it("collects everything by default and signs in with an API key", () => {
    expect(
      PANORAMA_OPTION_TOGGLES.every((t) => FALLBACK_PANORAMA_OPTIONS[t.key]),
    ).toBe(true);
    expect(FALLBACK_PANORAMA_OPTIONS.username).toBe("");
  });
});

describe("panorama progress", () => {
  const at = (phase: string) =>
    describeProgress({ progress: { phase } } as MerakiBuildJob).label;

  it("names every phase of a Panorama collection", () => {
    expect(
      [
        "panorama login",
        "panorama devices",
        "panorama device groups",
        "panorama templates",
        "panorama objects",
        "panorama policies",
        "panorama nat",
        "panorama network",
        "panorama vpn",
        "panorama global protect",
        "panorama device state",
      ].map(at),
    ).toEqual([
      "Signing in to Panorama",
      "Reading managed firewalls",
      "Reading device groups",
      "Reading templates and template stacks",
      "Reading address and service objects",
      "Reading security rules",
      "Reading NAT rules",
      "Reading interfaces and routing",
      "Reading IKE gateways and IPsec tunnels",
      "Reading GlobalProtect gateways and users",
      "Reading firewall state",
    ]);
  });
});

describe("appgate detail tabs", () => {
  it("files a gateway with interfaces, routing, users and entitlements under every tab", () => {
    const gw = details({
      sections: [
        table("Overview"),
        table("Interfaces"),
        table("Static routes"),
        table("Allowed destinations"),
        table("Entitlements"),
        table("Connected users"),
        table("Plexus inventory"),
      ],
      site_sections: [
        table("Site overview"),
        table("Network ranges"),
        table("Protected resources"),
        table("Name resolution"),
        table("Site DNS forwarding"),
      ],
    });
    expect(merakiViewsWithData(gw)).toEqual([
      "meraki",
      "interfaces",
      "vlans",
      "routing",
      "vpn",
      "firewall",
    ]);
    expect(
      merakiViewSections(gw, "interfaces").sections.map((s) => s.title),
    ).toEqual(["Interfaces", "Allowed destinations"]);
    expect(
      merakiViewSections(gw, "routing").sections.map((s) => s.title),
    ).toEqual(["Static routes"]);
    expect(merakiViewSections(gw, "vpn").sections.map((s) => s.title)).toEqual([
      "Connected users",
    ]);
    expect(
      merakiViewSections(gw, "firewall").sections.map((s) => s.title),
    ).toEqual(["Entitlements"]);
    expect(
      merakiViewSections(gw, "vlans").siteSections.map((s) => s.title),
    ).toEqual(["Network ranges", "Protected resources", "Name resolution"]);
    expect(
      merakiViewSections(gw, "meraki").sections.map((s) => s.title),
    ).toEqual(["Overview", "Plexus inventory"]);
    expect(
      merakiViewSections(gw, "meraki").siteSections.map((s) => s.title),
    ).toEqual(["Site overview", "Site DNS forwarding"]);
  });

  it("files the collective policy tables and a user's access under the firewall tab", () => {
    const collective = details({
      sections: [
        table("Appgate Collective"),
        table("Appliances"),
        table("Sites"),
        table("Policies"),
        table("Entitlements"),
        table("Conditions"),
        table("Ringfence rules"),
        table("IP pools"),
        table("Identity providers"),
      ],
    });
    expect(
      merakiViewSections(collective, "firewall").sections.map((s) => s.title),
    ).toEqual(["Policies", "Entitlements", "Conditions", "Ringfence rules"]);
    expect(
      merakiViewSections(collective, "meraki").sections.map((s) => s.title),
    ).toEqual([
      "Appgate Collective",
      "Appliances",
      "Sites",
      "IP pools",
      "Identity providers",
    ]);
    const user = details({
      sections: [
        table("Remote user"),
        table("Connecting from"),
        table("Connected to (Appgate)"),
        table("Entitlement results"),
        table("Firewall rules"),
      ],
    });
    expect(merakiViewsWithData(user)).toEqual(["meraki", "firewall"]);
    expect(
      merakiViewSections(user, "firewall").sections.map((s) => s.title),
    ).toEqual(["Entitlement results", "Firewall rules"]);
  });
});

describe("appgate collection options", () => {
  it("offers a toggle for every boolean option but certificate checking, in the documented order", () => {
    expect(APPGATE_OPTION_TOGGLES.map((t) => t.label)).toEqual([
      "Appliance health and sessions",
      "Policies and entitlements",
      "Connected users",
      "Per-user access details",
      "Correlate with Plexus inventory",
    ]);
    const booleans = Object.entries(FALLBACK_APPGATE_OPTIONS)
      .filter(
        ([key, value]) => typeof value === "boolean" && key !== "verify_tls",
      )
      .map(([key]) => key)
      .sort();
    expect(APPGATE_OPTION_TOGGLES.map((t) => t.key).sort()).toEqual(booleans);
    expect(APPGATE_OPTION_TOGGLES.every((t) => t.hint.length > 0)).toBe(true);
  });

  it("collects everything by default and checks the certificate", () => {
    expect(
      APPGATE_OPTION_TOGGLES.every((t) => FALLBACK_APPGATE_OPTIONS[t.key]),
    ).toBe(true);
    expect(FALLBACK_APPGATE_OPTIONS.verify_tls).toBe(true);
    expect(FALLBACK_APPGATE_OPTIONS.username).toBe("");
    expect(FALLBACK_APPGATE_OPTIONS.site_name_contains).toBe("");
  });
});

describe("cato collection options", () => {
  it("offers a toggle for every boolean option and starts the text options empty", () => {
    const booleans = Object.entries(FALLBACK_CATO_OPTIONS)
      .filter(([, value]) => typeof value === "boolean")
      .map(([key]) => key)
      .sort();
    expect(CATO_OPTION_TOGGLES.map((t) => t.key).sort()).toEqual(booleans);
    expect(FALLBACK_CATO_OPTIONS.site_name_contains).toBe("");
    // Empty: Cato's default remote user range (10.41.0.0/16) is assumed.
    expect(FALLBACK_CATO_OPTIONS.default_user_range).toBe("");
  });
});

describe("opnsense collection options", () => {
  it("offers a toggle for every boolean option but certificate checking, in the documented order", () => {
    expect(OPNSENSE_OPTION_TOGGLES.map((t) => t.label)).toEqual([
      "Gateways (status, loss, latency)",
      "VPN tunnels (IPsec, WireGuard, OpenVPN)",
      "High availability (CARP)",
      "Routing table",
      "Security audit of installed packages",
      "ARP, NDP and DHCP leases (MAC tracking and IPAM)",
      "Rule counters (unused firewall rules)",
      "Health and services",
      "Alias tables (URL tables, GeoIP, host names)",
      "Certificates (expiry alerts)",
      "IDS alerts (Suricata)",
      "Store config.xml as a config backup (the firewall must be an inventory host)",
      "Correlate with Plexus inventory",
    ]);
    const booleans = Object.entries(FALLBACK_OPNSENSE_OPTIONS)
      .filter(
        ([key, value]) => typeof value === "boolean" && key !== "verify_tls",
      )
      .map(([key]) => key)
      .sort();
    expect(OPNSENSE_OPTION_TOGGLES.map((t) => t.key).sort()).toEqual(booleans);
    expect(OPNSENSE_OPTION_TOGGLES.every((t) => t.hint.length > 0)).toBe(true);
  });

  it("collects everything by default and checks the certificate", () => {
    expect(
      OPNSENSE_OPTION_TOGGLES.every((t) => FALLBACK_OPNSENSE_OPTIONS[t.key]),
    ).toBe(true);
    expect(FALLBACK_OPNSENSE_OPTIONS.verify_tls).toBe(true);
    expect(OPNSENSE_URL_PLACEHOLDER).toBe("https://fw1.example.com");
  });
});

describe("appgate and cato progress", () => {
  const at = (phase: string) =>
    describeProgress({ progress: { phase } } as MerakiBuildJob).label;

  it("names every phase of an Appgate collection", () => {
    expect(
      [
        "appgate version",
        "appgate appliances",
        "appgate sites",
        "appgate policy",
        "appgate pools",
        "appgate users",
        "appgate sessions",
      ].map(at),
    ).toEqual([
      "Checking the Appgate API version",
      "Reading appliances",
      "Reading sites",
      "Reading policies and entitlements",
      "Reading IP pools and identity providers",
      "Reading connected users",
      "Reading per-user access",
    ]);
  });

  it("names the Cato routing and firewall phases", () => {
    expect(at("cato routing")).toBe("Reading BGP peers");
    expect(at("cato firewall")).toBe(
      "Reading the WAN and internet firewall rules",
    );
  });
});

describe("aws detail tabs", () => {
  it("files VPC sections under the shared tabs", () => {
    const vpc = details({
      sections: [table("Overview")],
      site_sections: [
        table("VPC overview"),
        table("Subnets"),
        table("Route tables"),
        table("Instances"),
        table("Security group rules"),
      ],
    });
    expect(merakiViewsWithData(vpc)).toEqual([
      "meraki",
      "vlans",
      "routing",
      "firewall",
    ]);
    expect(
      merakiViewSections(vpc, "vlans").siteSections.map((s) => s.title),
    ).toEqual(["Subnets"]);
    // Instances have no tab of their own; they stay on the summary.
    expect(
      merakiViewSections(vpc, "meraki").siteSections.map((s) => s.title),
    ).toEqual(["VPC overview", "Instances"]);
  });
});

describe("azure detail tabs", () => {
  it("files VNet sections under the shared tabs", () => {
    const vnet = details({
      sections: [table("Overview"), table("VNet peerings")],
      site_sections: [
        table("VNet overview"),
        table("Subnets"),
        table("Route tables"),
        table("Virtual machines"),
        table("Network security group rules"),
      ],
    });
    expect(merakiViewsWithData(vnet)).toEqual([
      "meraki",
      "vlans",
      "routing",
      "firewall",
    ]);
    expect(
      merakiViewSections(vnet, "firewall").siteSections.map((s) => s.title),
    ).toEqual(["Network security group rules"]);
    expect(
      merakiViewSections(vnet, "routing").sections.map((s) => s.title),
    ).toEqual(["VNet peerings"]);
  });
});

describe("gcp detail tabs", () => {
  it("files VPC network sections under the shared tabs", () => {
    const vpc = details({
      site_sections: [
        table("VPC network overview"),
        table("Subnets"),
        table("VPC routes"),
        table("Dynamic routes"),
        table("VPC peerings"),
        table("VM instances"),
        table("VPC firewall rules"),
      ],
    });
    expect(merakiViewsWithData(vpc)).toEqual([
      "meraki",
      "vlans",
      "routing",
      "firewall",
    ]);
    expect(
      merakiViewSections(vpc, "firewall").siteSections.map((s) => s.title),
    ).toEqual(["VPC firewall rules"]);
    expect(
      merakiViewSections(vpc, "routing").siteSections.map((s) => s.title),
    ).toEqual(["VPC routes", "Dynamic routes", "VPC peerings"]);
    expect(
      merakiViewSections(vpc, "vlans").siteSections.map((s) => s.title),
    ).toEqual(["Subnets"]);
    // VM instances have no tab of their own; they stay on the summary.
    expect(
      merakiViewSections(vpc, "meraki").siteSections.map((s) => s.title),
    ).toEqual(["VPC network overview", "VM instances"]);
  });
});

describe("sourceTypeLabel", () => {
  it("names every kind of map source", () => {
    expect(
      [
        "neighbors",
        "inventory",
        "meraki",
        "cato",
        "fmc",
        "panorama",
        "appgate",
        "opnsense",
        "aws",
        "azure",
        "gcp",
      ].map(sourceTypeLabel),
    ).toEqual([
      "Neighbor discovery",
      "Inventory",
      "Meraki",
      "Cato",
      "Cisco FMC",
      "Palo Alto Panorama",
      "Appgate",
      "OPNsense",
      "AWS",
      "Azure",
      "GCP",
    ]);
  });
});

describe("next collection", () => {
  const now = Date.parse("2026-10-26T12:00:00Z");

  it("is blank when the scheduler never collects the source", () => {
    expect(describeNextCollection(null, now)).toBe("");
    expect(describeNextCollection(undefined, now)).toBe("");
  });

  it("says the next pass once the source is due", () => {
    expect(describeNextCollection("2026-10-26T11:00:00+00:00", now)).toBe(
      "next scheduler pass",
    );
    // A stamp without a zone is UTC.
    expect(describeNextCollection("2026-10-26 12:00:00", now)).toBe(
      "next scheduler pass",
    );
  });

  it("shows the time of a later collection", () => {
    const iso = "2026-10-26T13:00:00+00:00";
    expect(describeNextCollection(iso, now)).toBe(formatBackendDateTime(iso));
  });
});

describe("aws discovery progress", () => {
  it("names the region and section and counts every section of every region", () => {
    expect(
      describeProgress({
        progress: {
          phase: "aws region",
          region: "us-west-2",
          section: "route tables",
          regions_done: 1,
          regions_total: 2,
          steps_done: 18,
          steps_total: 24,
        },
      }),
    ).toEqual({
      label: "Reading route tables in us-west-2 (region 2 of 2)",
      percent: 75,
    });
  });

  it("labels the phases before and after the regions, without a percent", () => {
    expect(describeProgress({ progress: { phase: "aws login" } })).toEqual({
      label: "Signing in to AWS",
      percent: null,
    });
    expect(
      describeProgress({ progress: { phase: "hybrid links" } }).label,
    ).toBe("Linking cloud gateways to inventory devices");
  });
});

describe("azure and gcp discovery progress", () => {
  it("names the section and the cloud and counts the sections", () => {
    expect(
      describeProgress({
        progress: {
          phase: "azure section",
          section: "virtual networks",
          steps_done: 3,
          steps_total: 8,
        },
      }),
    ).toEqual({ label: "Reading virtual networks in Azure", percent: 38 });
    expect(
      describeProgress({
        progress: {
          phase: "gcp section",
          section: "firewall rules",
          steps_done: 12,
          steps_total: 10,
        },
      }),
    ).toEqual({ label: "Reading firewall rules in GCP", percent: 100 });
  });

  it("labels the sign-in phases without a percent", () => {
    expect(describeProgress({ progress: { phase: "azure login" } })).toEqual({
      label: "Signing in to Azure",
      percent: null,
    });
    expect(describeProgress({ progress: { phase: "gcp login" } })).toEqual({
      label: "Signing in to GCP",
      percent: null,
    });
  });
});

describe("cato progress", () => {
  it("names every phase of a Cato collection", () => {
    const labels = [
      "cato sites",
      "cato site config",
      "cato users",
      "cato client reports",
      "cato ranges",
      "cato routing",
      "cato firewall",
      "cato split tunnel",
      "cato policies",
      "cato objects",
    ].map((phase) => describeProgress({ progress: { phase } }).label);
    expect(labels.every((label) => !label.startsWith("cato "))).toBe(true);
    expect(labels).toContain("Reading the Split Tunnel policy");
    expect(labels).toContain("Reading groups and other policy objects");
  });

  it("counts the API calls of a Cato collection", () => {
    expect(
      describeProgress({
        progress: { phase: "cato site config", calls_done: 3, calls_total: 21 },
      }),
    ).toEqual({
      label:
        "Reading site configuration and account DHCP / DNS (3 of 21 API calls)",
      percent: 14,
    });
  });
});

describe("collection progress cards", () => {
  const source = (part: Partial<TopologySource>): TopologySource => ({
    key: "cato:1",
    type: "cato",
    id: 1,
    name: "Example Cato",
    status: "success",
    last_collected_at: null,
    message: "",
    detail: "",
    warning_count: 0,
    collecting: false,
    can_collect: true,
    enabled: true,
    demo: false,
    ...part,
  });

  it("shows a collecting source from the sources list without a tracked job", () => {
    const cato = source({
      collecting: true,
      progress: { phase: "cato sites", calls_done: 3, calls_total: 21 },
    });
    const idle = source({ key: "cato:2", id: 2 });
    expect(collectionProgressCards([cato, idle], null, [])).toEqual([
      { source: cato, from: "source" },
    ]);
  });

  it("shows one card for the tracked job, from the list once it has progress", () => {
    const idle = source({});
    expect(collectionProgressCards([idle], idle, [])).toEqual([
      { source: idle, from: "job" },
    ]);
    // An older server: collecting but no progress.
    const bare = source({ collecting: true });
    expect(collectionProgressCards([bare], idle, [])).toEqual([
      { source: bare, from: "job" },
    ]);
    const reported = source({
      collecting: true,
      progress: { phase: "cato users" },
    });
    expect(collectionProgressCards([reported], idle, [])).toEqual([
      { source: reported, from: "source" },
    ]);
    // Not in the list at all: still shown.
    expect(collectionProgressCards([], idle, [])).toEqual([
      { source: idle, from: "job" },
    ]);
  });

  it("shows a cloud discovery started here until the list reports it", () => {
    const azure = source({
      key: "azure:7",
      type: "azure",
      id: 7,
      name: "Example subscription",
    });
    expect(collectionProgressCards([azure], null, [7])).toEqual([
      { source: azure, from: "cloud" },
    ]);
    const running = {
      ...azure,
      collecting: true,
      progress: { phase: "azure login" },
    };
    expect(collectionProgressCards([running], null, [7])).toEqual([
      { source: running, from: "source" },
    ]);
  });

  it("leaves neighbor discovery to its own dialog", () => {
    const neighbors = source({
      key: "neighbors",
      type: "neighbors",
      id: null,
      collecting: true,
    });
    expect(collectionProgressCards([neighbors], null, [])).toEqual([]);
  });
});
