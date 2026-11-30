"""Read-only resource snapshots for the existing administrator diagnostics API.

CPU percent measures API-process CPU seconds / wall seconds. No process
identifiers or filesystem paths are exposed. External worker liveness
remains the lease registry's concern.
"""
from __future__ import annotations

import math
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path


class RuntimeHealth:
    def __init__(self, home: str | Path):
        self.home = Path(home)
        self._lock = threading.Lock()
        self._previous: tuple[float, float] | None = None

    def snapshot(self) -> dict:
        result = {'as_of': datetime.now(timezone.utc).isoformat(),
                  'scope': 'api_process_and_data_volume',
                  'process': None, 'host_memory': None, 'data_volume': None,
                  'unavailable': []}
        try:
            import psutil
        except ImportError:
            psutil = None
        if psutil is not None:
            try:
                with self._lock:
                    proc = psutil.Process()
                    now = time.monotonic()
                    counters = proc.cpu_times()
                    total = float(counters.user + counters.system)
                    if not math.isfinite(total) or total < 0:
                        raise ValueError('Invalid CPU counter')
                    cpu = None
                    elapsed = None
                    if self._previous is not None:
                        t0, c0 = self._previous
                        if now - t0 >= .25 and total >= c0:
                            elapsed = now - t0
                            cpu = round((total - c0) / elapsed * 100, 2)
                    # Retain earlier sample for fast polling. An invalid or
                    # unmeasurably short interval must not fabricate 0% CPU.
                    if self._previous is None or elapsed is not None or total < self._previous[1]:
                        self._previous = (now, total)
                    result['process'] = {
                        'rss_bytes': int(proc.memory_info().rss),
                        'threads': int(proc.num_threads()),
                        'cpu_time_seconds': round(total, 3),
                        'cpu_percent': cpu,
                        'cpu_interval_seconds': round(elapsed, 3) if elapsed is not None else None,
                        'cpu_percent_basis': 'one_logical_cpu_100_percent',
                    }
            except (OSError, ValueError, psutil.Error):
                result['unavailable'].append('api_process')
            try:
                mem = psutil.virtual_memory()
                result['host_memory'] = {'total_bytes': int(mem.total), 'available_bytes': int(mem.available)}
            except (OSError, ValueError, psutil.Error):
                result['unavailable'].append('host_memory')
        else:
            result['unavailable'].extend(['api_process', 'host_memory'])
        try:
            disk = shutil.disk_usage(self.home)
            result['data_volume'] = {'total_bytes': int(disk.total), 'free_bytes': int(disk.free)}
        except OSError:
            result['unavailable'].append('data_volume')
        return result
