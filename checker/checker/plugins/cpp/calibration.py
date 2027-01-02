"""Teacher-only diagnostics for Catch2 reports. The grading plugin owns the verdict."""

from __future__ import annotations

import json
import math
import re
import subprocess
import xml.etree.ElementTree as ET
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

from checker.exceptions import BadConfig, PluginExecutionFailed
from checker.utils import print_info


def report_measurements(
    tree: ET.ElementTree[ET.Element[str]],
    results: dict[str, float],
    targets: dict[str, float],
    margin: Decimal,
) -> None:
    if len(results) != len(tree.findall(".//BenchmarkResults")):
        raise BadConfig("Use unique Catch2 benchmark names")
    if results.keys() != targets.keys():
        raise BadConfig(
            f"Check benchmark_values. Missing limits {sorted(results.keys() - targets.keys())}, "
            f"missing measurements {sorted(targets.keys() - results.keys())}"
        )
    if not results and tree.find(".//TestCase") is None:
        raise BadConfig("No Catch2 cases ran. Check the benchmark filters.")
    for name, ns in results.items():
        limit = targets[name]
        if not math.isfinite(ns) or ns <= 0 or not math.isfinite(limit):
            raise BadConfig(f"Invalid mean or limit for {name}")
        seconds = Decimal(str(ns)) * Decimal("1e-9")
        message = f"{name} mean {seconds.normalize()}s"
        if limit < 0:
            print_info(f"{message}, minimum {-limit:g}s (lower bound)")
            continue
        message += f", limit {limit:g}s"
        budget = seconds * (1 + margin)
        if Decimal(str(limit)) < budget:
            # Round up to three significant digits, preserving the full allowance.
            value = budget.quantize(
                Decimal(1).scaleb(budget.adjusted() - 2), rounding=ROUND_CEILING
            )
            message += f' | suggested benchmark_values pair for +{margin:%}: {json.dumps(name)}, "{value}"'
        print_info(message)


def explain_failure(
    xml_path: Path, error: PluginExecutionFailed, margin: Decimal
) -> None:
    """Distinguish executable failures from mean limits without hiding the original error."""
    if isinstance(error.__cause__, subprocess.TimeoutExpired):
        print_info(
            "Check the executable timeout and sample count. Changing mean limits cannot fix a timeout."
        )
        return

    print_info(
        "Check Catch2 assertions and runner requirements before adjusting benchmark_values."
    )
    try:
        tree = ET.parse(xml_path)
    except (OSError, ET.ParseError):
        return  # The executable may have stopped before finishing its report.

    for failure in tree.iter("Failure"):
        cpu = re.fullmatch(
            r"hardware_concurrency < (\d+)", (failure.text or "").strip()
        )
        if cpu:
            print_info(
                f"Use a runner with at least {cpu[1]} logical CPUs for grading and calibration."
            )

    # One assertion may run with several thread counts. Use the slowest case.
    durations: dict[str, int] = {}
    throughputs: dict[str, int] = {}
    for expr in tree.findall(".//Expression[@success='false']"):
        location = f"{expr.get('filename')}:{expr.get('line')}"
        expanded = " ".join((expr.findtext("Expanded") or "").split())
        duration = re.fullmatch(r"(\d+) ns < \d+ (?:ns|us|ms|s)", expanded)
        if duration:
            durations[location] = max(durations.get(location, 0), int(duration[1]))
        # A plain numeric comparison might be a correctness check. Only
        # suggest a rate for explicit operation counters, and qualify it.
        original = (expr.findtext("Original") or "").strip()
        count = re.match(r"(\d+)\b", expanded)
        if count and re.match(r"num_(reads|writes|operations)\s*>\s*\d", original):
            ops = int(count[1])
            if ops > 1:
                throughputs[location] = min(throughputs.get(location, ops), ops)

    for location, ns in durations.items():
        limit = int(ns * (1 + margin)) + 1  # strict inequality
        print_info(f"{location} for +{margin:%} runtime, try < {limit}ns")
    for location, ops in throughputs.items():
        floor = math.ceil(ops / (1 + margin)) - 1
        if floor > 0:
            print_info(
                f"{location} if measured over a fixed interval, try > {floor} operations"
            )
