"""Constants shared by the fleet agent and the Plexus ingestion route (stdlib only)."""

REPORT_PATH = "/api/server-agent/v1/report"
TOKEN_PREFIX = "plx_srv_"
HEALTH_INTERVAL = 60
OFFLINE_SECONDS = 5 * HEALTH_INTERVAL
MAX_REPORT_BYTES = 1024 * 1024
MAX_UNITS = 32
MAX_MOUNTS = 16
DISK_WARNING = 90
MAX_ARRAYS = 32  # md arrays and ZFS pools per report
MAX_DISKS = 16  # SMART reads per posture run
POSTURE_STALE_SECONDS = 2 * 3600
