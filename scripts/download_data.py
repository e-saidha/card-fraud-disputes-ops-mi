"""Download the Kaggle 'Credit Card Transactions' dataset (IBM TabFormer, by ealtman2019).

Requires a Kaggle API token (~/.kaggle/kaggle.json or ~/.kaggle/access_token, or the
KAGGLE_USERNAME / KAGGLE_KEY environment variables). Raw data is never committed.

    python scripts/download_data.py
"""
from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.config import load_config, path  # noqa: E402


def main() -> None:
    cfg = load_config()["data"]
    raw = path("raw_dir")
    raw.mkdir(parents=True, exist_ok=True)
    expected = [raw / f for f in cfg["files"].values()]
    if all(p.exists() for p in expected):
        print("Raw files already present - skipping download.")
        return
    cmd = ["kaggle", "datasets", "download", cfg["kaggle_dataset"], "-p", str(raw)]
    print("Running:", " ".join(cmd))
    if subprocess.run(cmd).returncode != 0:
        raise SystemExit(
            "Kaggle download failed. Check: (1) `pip install kaggle`; (2) an API token exists in "
            "~/.kaggle (Kaggle > Settings > API > Create New Token); (3) you have accepted the "
            "dataset's terms on kaggle.com."
        )
    for z in raw.glob("*.zip"):
        with zipfile.ZipFile(z) as zf:
            zf.extractall(raw)
        z.unlink()
    missing = [p.name for p in expected if not p.exists()]
    if missing:
        raise SystemExit(f"Download finished but files are missing: {missing}")
    print("Downloaded:", ", ".join(p.name for p in expected))


if __name__ == "__main__":
    main()
