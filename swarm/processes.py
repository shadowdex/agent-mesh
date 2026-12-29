"""Stopping programs together with everything they started."""

import logging
import os
import signal
from contextlib import suppress

import psutil

log = logging.getLogger("swarm")


def kill_group(pid: int) -> None:
    """Kill a process group, if anything is left of it."""
    # macOS answers "not permitted" when only a finished process remains.
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


def kill_tree(pid: int) -> None:
    """Kill a process and its descendants, whatever group they are in."""
    try:
        root = psutil.Process(pid)
        family = [root, *root.children(recursive=True)]
    except psutil.NoSuchProcess:
        return
    for process in family:
        with suppress(psutil.Error):
            process.kill()


def is_orphan(process: psutil.Process, prefix: str) -> bool:
    """A worker of this swarm whose supervisor died without stopping it."""
    if "worker" not in process.cmdline():
        return False
    if process.environ().get("SWARM_SUPERVISED") != prefix:
        return False
    parent = process.parent()
    return not parent or parent.pid == 1 or "up" not in parent.cmdline()


def stop_orphans(prefix: str) -> None:
    """They finish their job first; one left unfinished is reclaimed."""
    for process in psutil.process_iter():
        # Skip processes that are gone, or not ours to read.
        with suppress(psutil.Error, OSError):
            if is_orphan(process, prefix):
                log.warning("stopping leftover worker %s", process.pid)
                process.terminate()
