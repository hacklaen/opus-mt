"""
Per-pair OPUS-MT model loader with an LRU cache.

Each Helsinki-NLP/opus-mt-{src}-{tgt} model is converted lazily on
first use via the CLI tool ``ct2-transformers-converter`` (shipped
with the ``ctranslate2`` package), then loaded into a long-lived
``ctranslate2.Translator`` instance together with its original
``transformers.MarianTokenizer``.

Loaded pairs are kept in an ``OrderedDict`` bounded by
``MAX_LOADED_PAIRS``; the least-recently-used pair is evicted when
the bound is exceeded. All cache operations are guarded by a single
re-entrant lock to keep the FastAPI worker thread-safe.

Persistent layout under ``/models``::

    /models/{src}-{tgt}/                converted CTranslate2 model dir
    /models/.hf-cache/                  HuggingFace tokenizer cache
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import ctranslate2
from transformers import AutoTokenizer

LOG = logging.getLogger("opus-mt.loader")

MODELS_ROOT = Path(os.environ.get("MODELS_ROOT", "/models"))
MAX_LOADED_PAIRS = int(os.environ.get("MAX_LOADED_PAIRS", "6"))
WORKER_THREADS = int(os.environ.get("WORKER_THREADS", "4"))
DEVICE = os.environ.get("DEVICE", "cpu")
COMPUTE_TYPE = os.environ.get("COMPUTE_TYPE", "int8")


@dataclass
class LoadedPair:
    """A converted OPUS-MT model plus its tokenizer, ready to translate."""

    src: str
    tgt: str
    translator: ctranslate2.Translator
    tokenizer: AutoTokenizer


class ModelCache:
    """Bounded LRU cache of :class:`LoadedPair` instances, keyed by ``"src-tgt"``."""

    def __init__(self, max_pairs: int = MAX_LOADED_PAIRS) -> None:
        self._max = max_pairs
        self._cache: "OrderedDict[str, LoadedPair]" = OrderedDict()
        self._lock = threading.RLock()

    def loaded_pairs(self) -> list[str]:
        """Return the keys currently in the cache, MRU first."""
        with self._lock:
            return list(reversed(self._cache.keys()))

    def get(self, src: str, tgt: str) -> LoadedPair:
        """Return the loaded pair, loading and converting it on demand."""
        key = f"{src}-{tgt}"
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]

            pair = self._load(src, tgt)
            self._cache[key] = pair
            while len(self._cache) > self._max:
                evicted_key, _ = self._cache.popitem(last=False)
                LOG.info("Evicted LRU model: %s", evicted_key)
            return pair

    def _load(self, src: str, tgt: str) -> LoadedPair:
        model_dir = MODELS_ROOT / f"{src}-{tgt}"
        if not (model_dir / "model.bin").exists():
            _convert_pair(src, tgt, model_dir)

        LOG.info("Loading %s-%s from %s", src, tgt, model_dir)
        translator = ctranslate2.Translator(
            str(model_dir),
            device=DEVICE,
            compute_type=COMPUTE_TYPE,
            inter_threads=1,
            intra_threads=WORKER_THREADS,
        )
        tokenizer = AutoTokenizer.from_pretrained(
            f"Helsinki-NLP/opus-mt-{src}-{tgt}"
        )
        return LoadedPair(src=src, tgt=tgt, translator=translator, tokenizer=tokenizer)


def _convert_pair(src: str, tgt: str, model_dir: Path) -> None:
    """Convert a HuggingFace OPUS-MT model to CTranslate2 format on disk."""
    hf_id = f"Helsinki-NLP/opus-mt-{src}-{tgt}"
    LOG.info("Converting %s -> %s (compute_type=%s)", hf_id, model_dir, COMPUTE_TYPE)

    model_dir.parent.mkdir(parents=True, exist_ok=True)

    # The CLI is friendlier than the Python API: it handles snapshot
    # download, tokenizer extraction and final layout in one shot.
    try:
        subprocess.run(
            [
                "ct2-transformers-converter",
                "--model", hf_id,
                "--output_dir", str(model_dir),
                "--quantization", COMPUTE_TYPE,
                "--copy_files", "tokenizer_config.json",
                "--force",
            ],
            check=True,
        )
    except subprocess.CalledProcessError:
        # Half-converted directories must not become a permanent cache hit.
        if model_dir.exists():
            shutil.rmtree(model_dir, ignore_errors=True)
        raise


def preload(pairs: Iterable[str], cache: ModelCache) -> None:
    """Eager-load the configured default pairs at container startup."""
    for pair in pairs:
        pair = pair.strip()
        if not pair or "-" not in pair:
            continue
        src, tgt = pair.split("-", 1)
        try:
            cache.get(src, tgt)
        except Exception:  # pragma: no cover - logged for ops visibility
            LOG.exception("Failed to preload pair %s", pair)
