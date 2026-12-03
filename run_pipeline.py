"""Card Fraud & Disputes Operations MI - one-command pipeline.

Weekly run (warehouse already built):
    python run_pipeline.py --week 2019-37
Full rebuild from scratch (download -> slice -> load -> SQL -> simulate -> marts -> controls -> pack):
    python run_pipeline.py --rebuild --week 2019-37
Sign-off (CHECKED -> APPROVED):
    python run_pipeline.py --week 2019-37 --approve "A. Manager"
Prove the control gate:
    python run_pipeline.py --week 2019-37 --inject-failure      # exits 1, nothing published

Flow:  [rebuild?] -> refresh marts -> run controls -> DRAFT/CHECKED/APPROVED
       -> (only if controls pass) Excel MI pack + Tableau CSVs + dashboard
"""
from __future__ import annotations

import argparse
import logging
import shutil
import sys
import uuid
import warnings
from datetime import datetime, timezone

warnings.filterwarnings("ignore", category=FutureWarning)

from src import bq, controls, dashboard, ingest, queue_analysis, report, sensitivity, simulate, transform, tuning  # noqa: E402
from src.config import load_config, path  # noqa: E402

log = logging.getLogger("pipeline")


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--week", required=True, help="ISO reporting week, e.g. 2019-37 or 2019-W37")
    p.add_argument("--rebuild", action="store_true", help="rebuild the whole warehouse from the raw files")
    p.add_argument("--approve", metavar="NAME", help="sign off the pack (status APPROVED)")
    p.add_argument("--inject-failure", action="store_true", help="corrupt a copy of the cases table to prove controls block publishing")
    p.add_argument("--screenshots", action="store_true", help="also export dashboard PNGs to docs/img (slow: kaleido)")
    p.add_argument("--sample", action="store_true", help="also copy the pack to outputs/sample_pack (committed example)")
    return p.parse_args(argv)


def rebuild() -> None:
    log.info("=== REBUILD: ingest + load raw")
    if not (path("raw_dir") / load_config()["data"]["files"]["transactions"]).exists():
        import scripts.download_data as dl
        dl.main()
    bq.ensure_datasets()
    ingest.slice_and_profile()
    ingest.load_raw()
    log.info("=== REBUILD: staging + core detection (SQL)")
    transform.build_staging()
    transform.build_detection()
    log.info("=== REBUILD: simulated operations layer")
    simulate.run(load=True)
    log.info("=== REBUILD: rule tuning study (pandas, 2018) + queue improvement analysis")
    tuning.main()
    queue_analysis.run()
    sensitivity.run()


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("google", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    week = report.canonical_week(args.week)
    run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
    log.info("Run %s for week %s", run_id, week)
    bq.ensure_datasets()              # idempotent: recreates datasets after sandbox expiry
    controls.record_status(run_id, week, "DRAFT", None, "run started")

    if args.rebuild:
        rebuild()

    log.info("=== Refresh reporting marts")
    transform.build_marts()

    log.info("=== Controls")
    res = controls.run_controls(run_id, inject_failure=args.inject_failure)
    if not res.passed:
        failed = ", ".join(f"{r['check_id']} {r['check_name']}" for r in res.critical_failures)
        controls.record_status(run_id, week, "DRAFT", None, f"BLOCKED - critical control failure: {failed}")
        log.error("PUBLISHING BLOCKED - status remains DRAFT. Failed: %s", failed)
        log.error("See %s.control_log for run_id=%s", bq.render("{controls}"), run_id)
        return 1

    status = "APPROVED" if args.approve else "CHECKED"
    controls.record_status(run_id, week, "CHECKED", None, "all critical controls passed")
    if args.approve:
        controls.record_status(run_id, week, "APPROVED", args.approve, "signed off")

    log.info("=== Publish (status %s)", status)
    run_dir = path("runs_dir") / week
    pack = report.write_pack(week, run_id, status, args.approve, res.results, run_dir)
    report.write_extracts()
    dashboard.build(screenshots=args.screenshots)
    if args.sample:
        dest = path("sample_pack_dir")
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy(pack, dest / pack.name)
        log.info("  sample pack copied to %s", dest)
    log.info("Done. %.2f GB processed in BigQuery this run.", bq.BYTES_PROCESSED["total"] / 1e9)
    return 0


if __name__ == "__main__":
    sys.exit(main())
