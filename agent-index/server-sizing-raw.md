# Server sizing: raw disk numbers

Read this to see which tables grow per device type, behind [the disk figures](server-sizing.md#disk-per-device-and-per-message).

## Raw numbers

Per device and day, KiB, as table / index. **Days** is the default retention, **MiB kept** the mean of both runs.
The totals agree within 0.6%. Tables of
1 to 2 KiB a day (transitions, alerts) differ by more than 10% between the runs: they grew by a few 8 KiB pages only.
Tables under 0.005 MiB are left out. Cloud resources have none: each discovery replaces the last one.

### 48-port switch (52 interfaces, 38 in use)

| Table | Rows/day | Run 1 | Run 2 | Days | MiB kept |
|---|---|---|---|---|---|
| `interface_ts` | 14,888 | 1,845.8 / 1,149.2 | 1,847.0 / 1,118.8 | 35 | 101.87 |
| `metric_rollups` hourly | 11,520 | 2,809.4 / 637.7 | 2,809.9 / 637.7 | 30 | 101.00 |
| `metric_samples` | 137,457 | 18,140.5 / 8,757.2 | 18,131.2 / 8,742.5 | 2 | 52.51 |
| `metric_rollups` daily | 480 | 117.1 / 26.6 | 117.1 / 26.6 | 365 | 51.20 |
| `interface_ts_rollups` | 2,496 | 407.5 / 139.0 | 408.8 / 135.8 | 35 | 18.65 |
| `interface_ts_tiers` hourly | 1,248 | 223.0 / 68.9 | 223.7 / 68.9 | 60 | 17.12 |
| `monitoring_polls` | 288 | 353.2 / 65.8 | 320.2 / 65.5 | 30 | 11.79 |
| `sla_metrics` | 100 | 18.0 / 12.0 | 18.0 / 12.0 | 400 | 11.72 |
| `interface_ts_tiers` daily | 52 | 9.3 / 2.9 | 9.3 / 2.9 | 400 | 4.76 |
| `host_health_transitions` | 5 | 1.2 / 0.0 | 1.0 / 0.0 | 400 | 0.44 |
| `availability_transitions` | 5 | 0.0 / 1.0 | 0.0 / 1.0 | 400 | 0.39 |
| `monitoring_alerts` | 2 | 1.0 / 0.0 | 0.8 / 0.0 | 30 | 0.03 |

### Router (8 interfaces, 200 routes)

| Table | Rows/day | Run 1 | Run 2 | Days | MiB kept |
|---|---|---|---|---|---|
| `metric_rollups` hourly | 2,016 | 472.5 / 154.6 | 472.5 / 154.3 | 30 | 18.37 |
| `interface_ts` | 2,293 | 286.1 / 175.3 | 286.7 / 175.8 | 35 | 15.79 |
| `sla_metrics` | 100 | 17.1 / 11.3 | 17.2 / 11.3 | 400 | 11.11 |
| `metric_samples` | 24,085 | 3,016.9 / 2,206.4 | 3,016.2 / 2,203.9 | 2 | 10.20 |
| `metric_rollups` daily | 84 | 19.7 / 6.4 | 19.7 / 6.4 | 365 | 9.31 |
| `monitoring_polls` | 288 | 168.8 / 65.3 | 160.8 / 64.9 | 30 | 6.74 |
| `interface_ts_rollups` | 384 | 63.2 / 20.8 | 63.2 / 20.0 | 35 | 2.86 |
| `interface_ts_tiers` hourly | 192 | 34.8 / 11.1 | 34.8 / 11.1 | 60 | 2.69 |
| `interface_ts_tiers` daily | 8 | 1.4 / 0.5 | 1.4 / 0.5 | 400 | 0.75 |
| `availability_transitions` | 4 | 0.3 / 1.1 | 0.0 / 1.1 | 400 | 0.49 |
| `host_health_transitions` | 4 | 0.7 / 0.2 | 1.1 / 0.2 | 400 | 0.43 |
| `monitoring_alerts` | 2 | 0.9 / 0.0 | 0.9 / 0.0 | 30 | 0.03 |

### Firewall (12 interfaces, 10 VPN tunnels)

| Table | Rows/day | Run 1 | Run 2 | Days | MiB kept |
|---|---|---|---|---|---|
| `metric_rollups` hourly | 2,880 | 660.1 / 198.1 | 660.2 / 198.1 | 30 | 25.15 |
| `interface_ts` | 3,440 | 377.9 / 256.7 | 379.1 / 270.8 | 35 | 21.95 |
| `metric_samples` | 34,414 | 4,088.3 / 2,748.5 | 4,088.7 / 2,748.7 | 2 | 13.35 |
| `metric_rollups` daily | 120 | 27.5 / 8.3 | 27.5 / 8.3 | 365 | 12.75 |
| `sla_metrics` | 100 | 17.6 / 11.6 | 17.3 / 11.6 | 400 | 11.35 |
| `monitoring_polls` | 288 | 166.1 / 63.6 | 164.1 / 63.7 | 30 | 6.70 |
| `interface_ts_rollups` | 576 | 85.6 / 29.9 | 85.9 / 28.8 | 35 | 3.93 |
| `interface_ts_tiers` hourly | 288 | 48.3 / 15.7 | 48.0 / 15.7 | 60 | 3.74 |
| `interface_ts_tiers` daily | 12 | 2.0 / 0.7 | 2.0 / 0.7 | 400 | 1.04 |
| `availability_transitions` | 4 | 0.0 / 1.1 | 0.0 / 1.2 | 400 | 0.44 |
| `host_health_transitions` | 4 | 1.1 / 0.0 | 0.8 / 0.0 | 400 | 0.36 |
| `monitoring_alerts` | 2 | 1.5 / 0.0 | 1.1 / 0.0 | 30 | 0.04 |

### Access point polled by Plexus (3 interfaces)

| Table | Rows/day | Run 1 | Run 2 | Days | MiB kept |
|---|---|---|---|---|---|
| `sla_metrics` | 100 | 16.8 / 11.2 | 16.6 / 11.2 | 400 | 10.88 |
| `metric_rollups` hourly | 936 | 205.0 / 100.5 | 205.0 / 100.7 | 30 | 8.95 |
| `monitoring_polls` | 288 | 175.3 / 65.4 | 168.7 / 65.0 | 30 | 6.95 |
| `interface_ts` | 860 | 96.3 / 75.5 | 96.5 / 75.7 | 35 | 5.88 |
| `metric_samples` | 11,187 | 1,223.0 / 1,591.5 | 1,222.4 / 1,591.1 | 2 | 5.50 |
| `metric_rollups` daily | 39 | 8.5 / 4.2 | 8.5 / 4.2 | 365 | 4.54 |
| `interface_ts_rollups` | 144 | 21.6 / 7.5 | 21.6 / 7.3 | 35 | 0.99 |
| `interface_ts_tiers` hourly | 72 | 12.3 / 4.2 | 12.3 / 4.2 | 60 | 0.97 |
| `host_health_transitions` | 5 | 1.0 / 0.5 | 1.3 / 0.5 | 400 | 0.64 |
| `availability_transitions` | 5 | 0.3 / 1.1 | 0.3 / 1.1 | 400 | 0.55 |
| `interface_ts_tiers` daily | 3 | 0.5 / 0.2 | 0.5 / 0.2 | 400 | 0.27 |
| `monitoring_alerts` | 2 | 1.0 / 0.5 | 1.1 / 0.5 | 30 | 0.04 |

### Ping-only device

| Table | Rows/day | Run 1 | Run 2 | Days | MiB kept |
|---|---|---|---|---|---|
| `sla_metrics` | 100 | 16.5 / 11.0 | 16.5 / 11.0 | 400 | 10.73 |
| `monitoring_polls` | 288 | 61.4 / 69.7 | 63.6 / 69.0 | 30 | 3.86 |
| `metric_rollups` hourly | 168 | 31.3 / 21.1 | 31.3 / 21.1 | 30 | 1.54 |
| `metric_samples` | 2,015 | 150.7 / 369.6 | 150.8 / 369.6 | 2 | 1.02 |
| `metric_rollups` daily | 7 | 1.3 / 0.9 | 1.3 / 0.9 | 365 | 0.78 |
| `host_health_transitions` | 1 | 0.2 / 0.1 | 0.2 / 0.1 | 400 | 0.13 |
| `availability_transitions` | 1 | 0.0 / 0.2 | 0.0 / 0.3 | 400 | 0.10 |
| `monitoring_alerts` | 0 | 0.2 / 0.0 | 0.2 / 0.1 | 30 | 0.01 |

### Device read from a vendor API (Meraki)

| Table | Rows/day | Run 1 | Run 2 | Days | MiB kept |
|---|---|---|---|---|---|
| `wireless_ap_samples` | 12 | 0.7 / 0.9 | 0.7 / 0.9 | 30 | 0.05 |
