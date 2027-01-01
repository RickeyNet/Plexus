"""Constants shared by the host collectors and the Plexus ingestion routes (stdlib only)."""

REPORT_PATH = "/api/server-agent/v1/report"
TOKEN_PREFIX = "plx_srv_"
HEALTH_INTERVAL = 60
OFFLINE_SECONDS = 5 * HEALTH_INTERVAL
# A posture report carries the package inventory (at most MAX_PACKAGES rows of
# up to four PACKAGE_FIELD values; about 100 bytes a row in practice).
MAX_REPORT_BYTES = 4 * 1024 * 1024
MAX_UNITS = 32
MAX_MOUNTS = 16
DISK_WARNING = 90
MAX_ARRAYS = 32  # md arrays and ZFS pools per report
MAX_DISKS = 16  # SMART reads per posture run
POSTURE_INTERVAL = 30 * 60  # the Windows service sends a posture report this often
POSTURE_STALE_SECONDS = 2 * 3600
DEFENDER_SIGNATURE_DAYS = 7  # Microsoft Defender definitions older than this raise an alert
MAX_PACKAGES = 10_000  # inventory rows per report; the reported total stays the real count
# Every value of an inventory row: a dpkg or pacman package name or version
# (Debian Policy names and versions, Arch pkgname and epoch:pkgver-pkgrel).
PACKAGE_FIELD = r"^[A-Za-z0-9][A-Za-z0-9_+.@:~-]{0,127}$"
# Windows log events a Windows agent was told to send (off until its own
# configuration names them): the logs it may read, the events of one log in one
# health report (the rest of that run are counted as dropped), the length of an
# event's text, and how the stored event says where it came from.
EVENT_LOGS = ("System", "Application", "Security")
MAX_EVENTS = 100
MAX_EVENT_MESSAGE = 1000
EVENT_TRANSPORT = "agent"
# The virtualization report of a Windows agent on a Hyper-V server: how often
# the service sends it, how soon after one the next is accepted, how long a
# server's listing of a machine counts as current, how many complete reads in
# a row must miss a machine before it counts as gone, and the bounds of a report.
VIRTUALIZATION_INTERVAL = 5 * 60
VIRTUALIZATION_MIN_SECONDS = 60
VIRTUALIZATION_STALE_SECONDS = 3 * VIRTUALIZATION_INTERVAL
VIRTUALIZATION_MISSES = 3
MAX_VIRTUAL_MACHINES = 2048
MAX_VM_ADAPTERS = 12
MAX_VM_ADDRESSES = 16
MAX_VIRTUAL_SWITCHES = 64
MAX_CLUSTER_NODES = 64
MAX_HYPERV_VOLUMES = 256
