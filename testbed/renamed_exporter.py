"""The exporter with one metric under a new name, as after a careless upgrade. For the fault runner only."""

from __future__ import annotations

import os
from collections.abc import Iterator

from prometheus_client.core import Metric

from smokebell import exporter


class Renamed(exporter.DocChaseCollector):
    def collect(self) -> Iterator[Metric]:
        old = os.environ["RENAMED_METRIC"].removesuffix("_total")
        for metric in super().collect():
            if metric.name == old:
                metric.name = f"{old}_v2"
                metric.samples = [s._replace(name=s.name.replace(old, f"{old}_v2")) for s in metric.samples]
            yield metric


if __name__ == "__main__":
    exporter.main(Renamed)
