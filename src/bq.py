"""Thin BigQuery helpers.

Designed for the BigQuery *sandbox* (no billing):
  * no DML - every table is built with CREATE OR REPLACE TABLE ... AS SELECT
    or with a load job (WRITE_TRUNCATE / WRITE_APPEND);
  * tables expire after 60 days - so the whole warehouse is rebuilt from code;
  * cost-aware - bytes processed are logged for every query.
"""
from __future__ import annotations

import logging
import re
import warnings
from pathlib import Path

import pandas as pd

warnings.filterwarnings("ignore", category=FutureWarning, module="google")
from google.cloud import bigquery  # noqa: E402

from .config import SQL_DIR, datasets, load_config  # noqa: E402

log = logging.getLogger(__name__)
_client: bigquery.Client | None = None
BYTES_PROCESSED = {"total": 0}


def client() -> bigquery.Client:
    global _client
    if _client is None:
        cfg = load_config()
        _client = bigquery.Client(project=cfg["gcp"]["project"], location=cfg["gcp"]["location"])
    return _client


def ensure_datasets() -> None:
    """Create one dataset per warehouse layer if missing (idempotent)."""
    for layer, ds_id in datasets().items():
        ds = bigquery.Dataset(ds_id)
        ds.location = load_config()["gcp"]["location"]
        ds.description = f"card-fraud-disputes-ops-mi :: {layer} layer"
        client().create_dataset(ds, exists_ok=True)


def render(sql: str, params: dict | None = None) -> str:
    """Substitute {raw}, {staging}, {core}, {mart}, {controls} and any extra {params}."""
    values = {**datasets(), **(params or {})}
    # Only replace {name} tokens we know about so SQL braces (e.g. STRUCT) are untouched.
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), m.group(0))), sql)


def run(sql: str, params: dict | None = None, label: str = "") -> bigquery.table.RowIterator:
    job = client().query(render(sql, params))
    result = job.result()
    processed = job.total_bytes_processed or 0
    BYTES_PROCESSED["total"] += processed
    log.info("  %-45s %8.1f MB processed", label[:45], processed / 1e6)
    return result


def run_file(rel_path: str | Path, params: dict | None = None) -> None:
    """Run every statement in a .sql file (statements separated by ';' at line end)."""
    text = (SQL_DIR / rel_path).read_text(encoding="utf-8")
    run(text, params, label=str(rel_path))


def query_df(sql: str, params: dict | None = None) -> pd.DataFrame:
    job = client().query(render(sql, params))
    df = job.result().to_dataframe(create_bqstorage_client=False)
    BYTES_PROCESSED["total"] += job.total_bytes_processed or 0
    return df


def load_df(df: pd.DataFrame, table: str, append: bool = False,
            schema: list[bigquery.SchemaField] | None = None,
            cluster: list[str] | None = None) -> None:
    """Load a DataFrame with a load job (allowed in the sandbox, unlike DML)."""
    df = df.copy()
    dt_fields = []
    for c in df.columns:                       # BigQuery stores microseconds; keep whole seconds
        if pd.api.types.is_datetime64_any_dtype(df[c]):
            df[c] = df[c].dt.floor("s")
            dt_fields.append(bigquery.SchemaField(c, "DATETIME"))  # local time, no zone
    schema = schema or (dt_fields or None)
    cfg = bigquery.LoadJobConfig(
        write_disposition="WRITE_APPEND" if append else "WRITE_TRUNCATE",
        schema=schema,
        autodetect=False,
    )
    if cluster:
        cfg.clustering_fields = cluster
    client().load_table_from_dataframe(df, render(table), job_config=cfg).result()
    log.info("  loaded %-38s %10s rows", render(table), f"{len(df):,}")


def load_parquet(local_path: Path, table: str) -> None:
    cfg = bigquery.LoadJobConfig(source_format="PARQUET", write_disposition="WRITE_TRUNCATE")
    with open(local_path, "rb") as f:
        client().load_table_from_file(f, render(table), job_config=cfg).result()
    n = client().get_table(render(table)).num_rows
    log.info("  loaded %-38s %10s rows", render(table), f"{n:,}")


def scalar(sql: str, params: dict | None = None):
    rows = list(run(sql, params, label="scalar"))
    return rows[0][0] if rows else None
