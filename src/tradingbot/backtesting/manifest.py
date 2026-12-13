"""R-002: input manifest and verifiable run identity.

An ``InputManifest`` records every local input file a simulation actually used: role
(``daily_prices``, ``split_data``, ``scanner_candidates``, ``intraday_orb``,
``universe_model``), path relative to the data dir, SHA-256 of the bytes, size. The
important property is *which bytes*: for the parquet inputs the file is read **once** as
bytes, hashed, and parsed from those same bytes (``read_parquet``), so the hash is of
exactly what the simulation consumed – no second lookup, no window for a file to change
between reading and hashing. A role whose file is missing is recorded as ``missing`` with
its session and no invented hash. A path recorded twice with different bytes marks the run
``verifiable=False`` (``changed_during_run``).

The universe model goes the same way (R-002B): ``UniverseModel.read`` takes a ``reader``
and the manifest supplies one, so its seven files are hashed from exactly the bytes parsed,
once. The model's semantic ``checksum()`` is reported next to – never instead of – the byte
hashes.

``run_identity`` combines the git commit (with a dirty flag), the normalised configuration
and the manifest hash into an ``experiment_fingerprint``. A dirty working tree is reported
as such: the commit alone then does not identify the code. Hashes prove byte identity only –
not point-in-time correctness and not edge. Manifests contain file paths with tickers and
stay in the local, git-ignored data directory.
"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from tradingbot.data.intraday import IntradayStore
from tradingbot.data.store import ParquetStore
from tradingbot.data.universe_model import UniverseModel
from tradingbot.scanner.features import attach_splits
from tradingbot.scanner.pipeline import build_candidates, candidates_path

MANIFEST_VERSION = "1"
DAILY_PRICES = "daily_prices"
SPLIT_DATA = "split_data"
SCANNER_CANDIDATES = "scanner_candidates"
INTRADAY_ORB = "intraday_orb"
UNIVERSE_MODEL = "universe_model"
ROLES = (DAILY_PRICES, SPLIT_DATA, SCANNER_CANDIDATES, INTRADAY_ORB, UNIVERSE_MODEL)
VERIFIED, MISSING, CHANGED = "verified", "missing", "changed_during_run"
BEFORE_PARSE, AFTER_READ = "bytes_before_parse", "after_read"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class InputEntry:
    role: str
    path: str  # relative to the data dir, posix separators; never an absolute machine path
    sha256: str | None
    size: int | None
    status: str  # verified | missing | changed_during_run
    hash_timing: str | None = None  # bytes_before_parse | after_read
    session: str | None = None  # ISO date for per-session inputs (ORB)
    note: str = ""

    def key(self) -> tuple:
        return (self.role, self.path, self.session or "")


@dataclass
class InputManifest:
    root: Path
    entries: list[InputEntry] = field(default_factory=list)
    verifiable: bool = True
    notes: list[str] = field(default_factory=list)

    # --- paths ---------------------------------------------------------------------------------

    def relative(self, path: Path) -> str:
        try:
            return Path(path).resolve().relative_to(Path(self.root).resolve()).as_posix()
        except ValueError:
            self.verifiable = False
            self.notes.append(f"input outside data dir: {Path(path).name}")
            return f"outside_data_dir/{Path(path).name}"

    # --- recording -----------------------------------------------------------------------------

    def _add(self, entry: InputEntry) -> InputEntry:
        for i, old in enumerate(self.entries):
            if old.key() != entry.key():
                continue
            if old.sha256 == entry.sha256 and old.status == entry.status:
                return old  # same bytes seen again: one entry
            changed = InputEntry(
                old.role, old.path, old.sha256, old.size, CHANGED, old.hash_timing, old.session,
                f"bytes differed between two reads ({old.sha256} vs {entry.sha256})",
            )  # fmt: skip
            self.entries[i] = changed
            self.verifiable = False
            return changed
        self.entries.append(entry)
        return entry

    def read_bytes(self, role: str, path: Path, *, session: date | None = None) -> bytes:
        """Read the file once, hash those bytes, record, return them for parsing."""
        data = Path(path).read_bytes()
        self._add(
            InputEntry(
                role,
                self.relative(path),
                sha256_bytes(data),
                len(data),
                VERIFIED,
                BEFORE_PARSE,
                session.isoformat() if session else None,
            )
        )
        return data

    def read_parquet(self, role: str, path: Path, *, session: date | None = None) -> pd.DataFrame:
        return pd.read_parquet(io.BytesIO(self.read_bytes(role, path, session=session)))

    def record_existing(self, role: str, path: Path, *, note: str = "") -> InputEntry:
        """Hash a file that something else already read (after-read timing)."""
        data = Path(path).read_bytes()
        return self._add(
            InputEntry(
                role,
                self.relative(path),
                sha256_bytes(data),
                len(data),
                VERIFIED,
                AFTER_READ,
                None,
                note,
            )  # fmt: skip
        )

    def record_missing(self, role: str, hint: str, *, session: date | None = None) -> InputEntry:
        return self._add(
            InputEntry(
                role, hint, None, None, MISSING, None, session.isoformat() if session else None
            )
        )

    # --- output --------------------------------------------------------------------------------

    def sorted_entries(self) -> list[InputEntry]:
        return sorted(self.entries, key=lambda e: e.key())

    def hash(self) -> str:
        canon = [{k: v for k, v in asdict(e).items() if k != "note"} for e in self.sorted_entries()]
        return hashlib.sha256(
            json.dumps(canon, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def to_dict(self) -> dict:
        ents = self.sorted_entries()
        return {
            "manifest_version": MANIFEST_VERSION,
            "input_manifest_hash": self.hash(),
            "verifiable": self.verifiable,
            "entries": [asdict(e) for e in ents],
            "counts": {
                "by_role": {r: sum(1 for e in ents if e.role == r) for r in ROLES},
                "verified": sum(1 for e in ents if e.status == VERIFIED),
                "missing": sum(1 for e in ents if e.status == MISSING),
                "changed_during_run": sum(1 for e in ents if e.status == CHANGED),
            },
            "notes": list(self.notes)
            + ["hashes prove byte identity only: not point-in-time correctness, not edge"],
        }

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path


# --- tracked readers ----------------------------------------------------------------------------


class TrackedMinuteBars:
    """``minute_bars(ticker, session)`` for the ORB entry model that records the exact file
    it parses. Same selection as ``IntradayStore.read_latest`` (last sorted fetch of the
    session), same return values (frame or None); the file is parsed from the hashed bytes."""

    def __init__(self, istore: IntradayStore, manifest: InputManifest):
        self.istore, self.manifest = istore, manifest

    def __call__(self, ticker: str, session_date: date) -> pd.DataFrame | None:
        files = self.istore.fetches(ticker, session_date)
        if not files:
            hint = self.manifest.relative(self.istore.dir(ticker)) + "/" + session_date.isoformat()
            self.manifest.record_missing(INTRADAY_ORB, hint, session=session_date)
            return None
        return self.manifest.read_parquet(INTRADAY_ORB, files[-1], session=session_date)


def tracked_series(
    store: ParquetStore,
    manifest: InputManifest,
    source: str,
    ticker: str,
    splits_from: str | None = None,
) -> pd.DataFrame:
    """``store.read_processed`` (+ ``attach_splits``) parsed from hashed bytes."""
    s = store.validate_processed(
        manifest.read_parquet(DAILY_PRICES, store.processed_path(source, ticker)), source, ticker
    )
    if splits_from:
        sp = store.validate_processed(
            manifest.read_parquet(SPLIT_DATA, store.processed_path(splits_from, ticker)),
            splits_from,
            ticker,
        )
        s = attach_splits(s, sp)
    return s


def tracked_candidates(
    store: ParquetStore, manifest: InputManifest, source: str, ticker: str
) -> pd.DataFrame:
    """``read_candidates`` from hashed bytes; a missing table is built first (as the scripts
    always did) and the file that was built is the one recorded."""
    path = candidates_path(store, source, ticker)
    if not path.exists():
        build_candidates(store, source, ticker)
        manifest.notes.append(f"{SCANNER_CANDIDATES} built during run: {manifest.relative(path)}")
    return manifest.read_parquet(SCANNER_CANDIDATES, path)


UNIVERSE_FILES = (
    "manifest.json",
    "instruments.parquet",
    "listings.parquet",
    "ticker_spans.parquet",
    "identifiers.parquet",
    "delistings.parquet",
    "corporate_actions.parquet",
)


def tracked_universe_model(root: Path, manifest: InputManifest, version: str) -> UniverseModel:
    """``UniverseModel.read`` through the manifest (R-002B): each of the seven files is read
    once, the bytes are hashed and the model is parsed from those same bytes
    (``hash_timing=bytes_before_parse``). A missing or corrupt required file raises – a run
    never ends with a manifest that claims verified inputs it could not read. The semantic
    ``checksum()`` goes to the notes, apart from the byte hashes."""
    model = UniverseModel.read(
        root, version, reader=lambda p: manifest.read_bytes(UNIVERSE_MODEL, p)
    )
    manifest.notes.append(f"{UNIVERSE_MODEL} {version}: semantic_checksum={model.checksum()}")
    return model


# --- run identity -------------------------------------------------------------------------------


def git_dirty() -> bool | None:
    try:
        out = subprocess.check_output(["git", "status", "--porcelain"], text=True, timeout=5)
    except Exception:  # noqa: BLE001 - outside a repo or git missing
        return None
    return bool(out.strip())


VOLATILE_ARGS = ("run_id", "data_dir")


def normalised_config(config: dict) -> dict:
    """The configuration without volatile fields: timestamps, run id, machine paths, git."""
    out = {k: v for k, v in config.items() if k not in ("git_commit", "config_hash", "run_id")}
    if isinstance(out.get("args"), dict):
        out["args"] = {k: v for k, v in out["args"].items() if k not in VOLATILE_ARGS}
    return out


def run_identity(
    config: dict,
    manifest: InputManifest | None,
    *,
    commit: str | None,
    dirty: bool | None,
    config_hash_fn: Callable[[dict], str],
) -> dict:
    """``config_hash`` (existing field), ``input_manifest_hash`` and the
    ``experiment_fingerprint`` over (commit, dirty flag, normalised config, manifest hash)."""
    norm = normalised_config(config)
    cfg_hash = config_hash_fn(norm)
    man_hash = manifest.hash() if manifest is not None else None
    verifiable = manifest.verifiable if manifest is not None else False
    material = {
        "git_commit": commit,
        "git_dirty": dirty,
        "config_hash_normalised": cfg_hash,
        "input_manifest_hash": man_hash,
    }
    fp = hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()
    if dirty:
        note = (
            "git working tree is dirty: the commit alone does not identify the code; "
            "the fingerprint is not a reproducibility guarantee"
        )
    elif commit is None:
        note = "no git commit available: code version unknown"
    elif manifest is None:
        note = "no input manifest: inputs unverified"
    elif not verifiable:
        note = "inputs not verifiable (changed during run or outside data dir)"
    else:
        note = "byte identity of inputs and code at this commit; not point-in-time, not edge"
    return {
        "git_commit": commit,
        "git_dirty": dirty,
        "config_hash_normalised": cfg_hash,
        "input_manifest_hash": man_hash,
        "inputs_verifiable": verifiable,
        "experiment_fingerprint": fp,
        "reproducibility_note": note,
    }
