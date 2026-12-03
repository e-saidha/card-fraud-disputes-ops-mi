"""Run the SQL layers in dependency order (raw -> staging -> core -> marts).

Every table is CREATE OR REPLACE, so a run is idempotent and the warehouse can be
rebuilt from nothing after the sandbox's 60-day table expiry.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta

from . import bq
from .config import load_config

log = logging.getLogger(__name__)

STAGING = ["staging/01_stg_transactions.sql", "staging/02_stg_cards_users.sql"]
CORE_DETECTION = ["core/01_core_transactions.sql", "core/02_core_alerts.sql", "core/03_alert_outcomes.sql"]
MARTS = [
    "marts/01_mart_kpi_weekly.sql",
    "marts/02_mart_rule_performance.sql",
    "marts/03_mart_ops_daily.sql",
    "marts/04_mart_disputes.sql",
]


def sql_params() -> dict:
    """Flatten config.yaml into {TOKEN: value} for the SQL templates."""
    cfg = load_config()
    params = {
        "alert_start": cfg["data"]["alert_start"],
        # last complete ISO week of the slice (Mon..Sun) - KPIs never include a partial week
        "last_week_start": last_week_start(),
        "last_week_end": last_week_start() + timedelta(days=6),
        "tuning_year": cfg["data"]["tuning_year"],
        "reporting_year": cfg["data"]["reporting_year"],
        "cross_border_bonus": cfg["rules"]["cross_border_bonus"],
        **cfg["alerting"],
        "sla_hours": cfg["simulation"]["alert_queue"]["sla_hours"],
    }
    for rule, spec in cfg["rules"].items():
        if isinstance(spec, dict):
            for k, v in spec.items():
                params[f"{rule}__{k}"] = v
    return params


def last_week_start() -> date:
    end = date.fromisoformat(str(load_config()["data"]["slice_end"]))
    sunday = end - timedelta(days=(end.weekday() + 1) % 7)   # last Sunday on/before slice end
    return sunday - timedelta(days=6)


def run_layer(files: list[str]) -> None:
    params = sql_params()
    for f in files:
        bq.run_file(f, params)


def build_staging() -> None:
    log.info("Staging layer")
    run_layer(STAGING)


def build_detection() -> None:
    log.info("Core layer: features, alerts, outcomes")
    run_layer(CORE_DETECTION)


def build_marts() -> None:
    log.info("Reporting marts")
    run_layer(MARTS)
