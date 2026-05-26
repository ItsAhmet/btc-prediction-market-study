"""Task 1.1 — download raw BTC OHLCV data from Bitstamp (primary) and Kraken (cross-check).

This script ONLY downloads bytes to data/raw/. It does NOT clean, dedupe, or
transform — those are Tasks 1.2 and 1.4. Per spec Section 1.1: raw files are
never edited.

Usage
-----
    python -m src.data_pipeline.download                # download both, skip if files exist
    python -m src.data_pipeline.download --force        # re-download everything
    python -m src.data_pipeline.download --source bitstamp
    python -m src.data_pipeline.download --source kraken

All URLs, raw file paths, and per-source schemas live in config.yaml. This
script reads them; it does not embed source URLs in code (single source of
truth — verified live in Task 1.1).
"""
from __future__ import annotations

import argparse
import shutil
import sys
import zipfile
from pathlib import Path

import gdown
import pandas as pd
import requests
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config.yaml"


def load_config() -> dict:
    with open(CONFIG_PATH) as f:
        return yaml.safe_load(f)


def get_source(cfg: dict, name: str) -> dict:
    for src in cfg["data"]["sources"]:
        if src["name"] == name:
            return src
    raise KeyError(f"source {name!r} not found in config.yaml")


def http_download(url: str, dest: Path, force: bool) -> bool:
    """Stream-download `url` to `dest`. Skips if dest exists unless `force`."""
    if dest.exists() and not force:
        print(f"[skip]     {dest.name}  (exists, --force to re-download)")
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"[download] {url}")
    print(f"           -> {dest}")
    with requests.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        # Write to .partial then rename: prevents a half-downloaded file from
        # passing the next "skip if exists" check.
        partial = dest.with_suffix(dest.suffix + ".partial")
        with open(partial, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
        partial.rename(dest)
    print(f"[ok]       {dest.name}  ({dest.stat().st_size:,} bytes)")
    return True


def gdrive_download(file_id: str, dest: Path, force: bool) -> bool:
    """Download a Google Drive file by id, via gdown (handles confirm-token)."""
    if dest.exists() and not force:
        print(f"[skip]     {dest.name}  (exists, --force to re-download)")
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"[download] gdrive:{file_id}")
    print(f"           -> {dest}")
    partial = dest.with_suffix(dest.suffix + ".partial")
    gdown.download(id=file_id, output=str(partial), quiet=False)
    if not partial.exists() or partial.stat().st_size == 0:
        raise RuntimeError(f"gdown returned no file at {partial}")
    partial.rename(dest)
    print(f"[ok]       {dest.name}  ({dest.stat().st_size:,} bytes)")
    return True


def extract_from_zip(bundle: Path, member_name: str, dest: Path, force: bool) -> bool:
    """Extract a single named CSV from a ZIP. Walks all subpaths to find it."""
    if dest.exists() and not force:
        print(f"[skip]     {dest.name}  (exists, --force to re-extract)")
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(bundle) as zf:
        matches = [
            n for n in zf.namelist()
            if n == member_name or n.endswith("/" + member_name)
        ]
        if not matches:
            sample = zf.namelist()[:8]
            raise FileNotFoundError(
                f"{member_name!r} not found in {bundle.name}. "
                f"First entries: {sample}"
            )
        member = matches[0]
        print(f"[extract]  {member}  ->  {dest}")
        with zf.open(member) as src, open(dest, "wb") as dst:
            shutil.copyfileobj(src, dst)
    print(f"[ok]       {dest.name}  ({dest.stat().st_size:,} bytes)")
    return True


def summarize_csv(path: Path, columns: list[str], has_header: bool, label: str) -> None:
    """Print row count, column list, and timestamp range for a CSV.

    Memory note: only the `timestamp` column is loaded (int64). For Bitstamp
    bulk (~7M rows) that is ~56 MB, well within RAM.
    """
    print(f"\n--- {label}  ({path.name}) ---")
    is_gz = path.suffix == ".gz"
    read_kwargs: dict = {"compression": "gzip"} if is_gz else {}
    if has_header:
        ts = pd.read_csv(
            path, usecols=["timestamp"], dtype={"timestamp": "int64"}, **read_kwargs
        )["timestamp"]
        # Verify header columns match the configured schema.
        header_cols = pd.read_csv(path, nrows=0, **read_kwargs).columns.tolist()
    else:
        ts = pd.read_csv(
            path,
            header=None,
            names=columns,
            usecols=["timestamp"],
            dtype={"timestamp": "int64"},
            **read_kwargs,
        )["timestamp"]
        header_cols = columns  # asserted by config, not by file
    ts_min, ts_max = int(ts.min()), int(ts.max())
    dt_min = pd.to_datetime(ts_min, unit="s", utc=True)
    dt_max = pd.to_datetime(ts_max, unit="s", utc=True)
    print(f"rows:        {len(ts):,}")
    print(f"columns:     {header_cols}")
    print(f"ts range:    {ts_min} .. {ts_max}")
    print(f"UTC range:   {dt_min} .. {dt_max}")


def do_bitstamp(cfg: dict, force: bool) -> None:
    src = get_source(cfg, "bitstamp")
    raw_dir = REPO_ROOT / cfg["data"]["paths"]["raw_dir"]
    bulk = raw_dir / src["raw_files"]["bulk"]
    updates = raw_dir / src["raw_files"]["updates"]

    print("\n========== Bitstamp (primary) ==========")
    http_download(src["urls"]["bulk"], bulk, force)
    http_download(src["urls"]["updates"], updates, force)
    summarize_csv(bulk, src["schema"]["columns"], src["schema"]["has_header"], "bulk")
    summarize_csv(updates, src["schema"]["columns"], src["schema"]["has_header"], "updates")


def do_kraken(cfg: dict, force: bool) -> None:
    src = get_source(cfg, "kraken")
    raw_dir = REPO_ROOT / cfg["data"]["paths"]["raw_dir"]
    bundle = raw_dir / src["raw_files"]["bundle"]
    extracted = raw_dir / src["raw_files"]["extracted"]
    member = src["raw_files"]["csv_in_zip"]
    drive_id = src["urls"]["ohlcvt_bundle_gdrive_id"]

    print("\n========== Kraken (cross-check) ==========")
    gdrive_download(drive_id, bundle, force)
    extract_from_zip(bundle, member, extracted, force)
    summarize_csv(extracted, src["schema"]["columns"], src["schema"]["has_header"], "XBTUSD_1")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Task 1.1: download raw BTC OHLCV data (Bitstamp + Kraken).",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="re-download even if files exist on disk",
    )
    parser.add_argument(
        "--source", choices=["bitstamp", "kraken", "both"], default="both",
        help="which source to download (default: both)",
    )
    args = parser.parse_args()

    cfg = load_config()
    if args.source in ("bitstamp", "both"):
        do_bitstamp(cfg, args.force)
    if args.source in ("kraken", "both"):
        do_kraken(cfg, args.force)
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
