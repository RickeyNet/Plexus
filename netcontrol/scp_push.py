"""SCP push to a device that netmiko's ``file_transfer`` has no support for."""

from __future__ import annotations

from typing import Any


def scp_put(conn: Any, local_path: str, remote_path: str, progress: Any, timeout: float) -> None:
    """Send ``local_path`` to ``remote_path`` over SCP with the sign-in of the
    netmiko session ``conn``. Blocking: run it in a thread."""
    from netmiko.scp_handler import SCPConn

    scp_conn = SCPConn(conn, socket_timeout=timeout, progress4=progress)
    try:
        scp_conn.scp_transfer_file(local_path, remote_path)
    finally:
        scp_conn.close()
