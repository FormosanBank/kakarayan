"""Stage measurements kept outside immutable release artifacts."""

import json
import os
import resource
import sys
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

# Starting processes costs more than it saves on a small release.
PARALLEL_BYTES = 64 * 1024 * 1024


def _timed(job: Callable[[], Any]) -> tuple[float, Any]:
    started = time.perf_counter()
    value = job()
    return time.perf_counter() - started, value


class StageProfile:
    def __init__(self) -> None:
        self.started = self.previous = time.perf_counter()
        self.stages: list[dict[str, object]] = []

    def mark(self, name: str, **measurements: object) -> None:
        now = time.perf_counter()
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        row = {
            "stage": name,
            "seconds": round(now - self.previous, 3),
            "peak_rss_bytes": peak if sys.platform == "darwin" else peak * 1024,
            **measurements,
        }
        self.stages.append(row)
        self.previous = now

    def run(self, jobs: Mapping[str, Callable[[], Any]], *, parallel: bool) -> dict[str, Any]:
        """Run independent stages, in processes when the release is large enough to gain."""
        if not parallel:
            results = {name: _timed(job) for name, job in jobs.items()}
        else:
            with ProcessPoolExecutor(os.cpu_count()) as pool:
                futures = {name: pool.submit(_timed, job) for name, job in jobs.items()}
                results = {name: future.result() for name, future in futures.items()}
        self.stages.extend(
            {"stage": name, "seconds": round(seconds, 3), "parallel": parallel}
            for name, (seconds, _) in results.items()
        )
        self.previous = time.perf_counter()
        return {name: value for name, (_, value) in results.items()}

    def write(self, path: Path, **identity: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    **identity,
                    "seconds": round(time.perf_counter() - self.started, 3),
                    "stages": self.stages,
                },
                indent=2,
            )
            + "\n"
        )
