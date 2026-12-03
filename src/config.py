"""Configuration loading and shared paths.

All tunable parameters live in config.yaml at the repo root. This module loads
it once and exposes helpers so no other module hard-codes a path or a number.
"""
from __future__ import annotations

import subprocess
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SQL_DIR = ROOT / "sql"
OUTPUTS = ROOT / "outputs"
DOCS = ROOT / "docs"


@lru_cache(maxsize=1)
def load_config() -> dict:
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if not cfg["gcp"].get("project"):
        cfg["gcp"]["project"] = _gcloud_project()
    return cfg


def _gcloud_project() -> str:
    """Read the active project from `gcloud config` so nothing is hard-coded."""
    try:
        out = subprocess.run(
            "gcloud config get-value project",
            shell=True, capture_output=True, text=True, check=True,
        ).stdout.strip()
    except subprocess.CalledProcessError as exc:  # pragma: no cover
        raise SystemExit("Could not read gcloud project. Run `gcloud config set project <id>`.") from exc
    if not out or out == "(unset)":
        raise SystemExit("No gcloud project set. Run `gcloud config set project <id>`.")
    return out


def path(key: str) -> Path:
    """Resolve a path from the `paths:` block of config.yaml relative to the repo root."""
    return ROOT / load_config()["paths"][key]


def datasets() -> dict[str, str]:
    """Fully-qualified BigQuery dataset ids for each warehouse layer."""
    cfg = load_config()
    p = cfg["gcp"]["project"]
    return {layer: f"{p}.{name}" for layer, name in cfg["gcp"]["datasets"].items()}
