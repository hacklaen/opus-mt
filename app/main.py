"""
FastAPI server for OPUS-MT inference.

Exposes a LibreTranslate-shaped REST surface so existing clients can
switch over with minimal transport changes:

* ``POST /translate`` — translate a batch of plain-text strings
* ``GET  /languages`` — list supported language codes
* ``GET  /models``    — diagnostic: currently loaded pairs
* ``GET  /health``    — container liveness probe

This server can run open on an internal Docker network or enforce
API-key authentication when OPUS_MT_API_KEYS=true is configured.
"""

from __future__ import annotations

import logging
import os
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from .loader import MAX_LOADED_PAIRS, ModelCache, preload

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
LOG = logging.getLogger("opus-mt.main")

DEFAULT_PAIRS = [
    p.strip() for p in os.environ.get("DEFAULT_PAIRS", "").split(",") if p.strip()
]


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


API_KEYS_ENABLED = _env_flag("OPUS_MT_API_KEYS", default=False)
VALID_API_KEYS = {
    key.strip()
    for key in os.environ.get("OPUS_MT_API_KEYS_LIST", "").split(",")
    if key.strip()
}

# Static language list. OPUS-MT ships per-pair models, so "supported
# languages" really means "languages that appear in any pair we expect
# to load". Unknown pairs are still attempted at /translate time and
# fail loudly.
SUPPORTED_LANGUAGES = [
    {"code": "de", "name": "Deutsch"},
    {"code": "en", "name": "English"},
    {"code": "fr", "name": "Français"},
    {"code": "es", "name": "Español"},
    {"code": "it", "name": "Italiano"},
    {"code": "nl", "name": "Nederlands"},
    {"code": "pt", "name": "Português"},
    {"code": "ru", "name": "Русский"},
    {"code": "et", "name": "Eesti"},
    {"code": "pl", "name": "Polski"},
    {"code": "sv", "name": "Svenska"},
    {"code": "da", "name": "Dansk"},
    {"code": "fi", "name": "Suomi"},
]


class TranslateRequest(BaseModel):
    """Request body for ``POST /translate`` — mirrors LibreTranslate."""

    q: list[str] = Field(..., description="One or more source strings.")
    source: str = Field(..., description="ISO 639-1 source language code.")
    target: str = Field(..., description="ISO 639-1 target language code.")
    api_key: str | None = Field(
        None,
        description="Optional API key. Required when OPUS_MT_API_KEYS=true.",
    )
    format: Literal["text"] = Field(
        "text",
        description=(
            "Only 'text' is supported. OPUS-MT does not reliably preserve "
            "HTML markup; callers should extract text nodes before translation."
        ),
    )


class TranslateResponse(BaseModel):
    """Response body for ``POST /translate`` — mirrors LibreTranslate."""

    translatedText: list[str]


app = FastAPI(title="OPUS-MT inference", version="1.1.0")
cache = ModelCache(max_pairs=MAX_LOADED_PAIRS)


def require_api_key(request: Request, api_key: str | None = None) -> None:
    if not API_KEYS_ENABLED:
        return
    if not VALID_API_KEYS:
        LOG.warning("OPUS_MT_API_KEYS=true but OPUS_MT_API_KEYS_LIST is empty")
        raise HTTPException(status_code=503, detail="API keys enabled but no valid keys configured")

    header_key = request.headers.get("x-api-key")
    query_key = request.query_params.get("api_key")
    provided = api_key or header_key or query_key
    if provided not in VALID_API_KEYS:
        raise HTTPException(status_code=403, detail="Invalid or missing API key")


@app.on_event("startup")
def _startup() -> None:
    if API_KEYS_ENABLED and not VALID_API_KEYS:
        message = "OPUS_MT_API_KEYS=true requires at least one key in OPUS_MT_API_KEYS_LIST"
        LOG.critical(message)
        raise RuntimeError(message)
    if DEFAULT_PAIRS:
        LOG.info("Eager-loading default pairs: %s", DEFAULT_PAIRS)
        preload(DEFAULT_PAIRS, cache)


@app.get("/health")
def health() -> dict:
    """Cheap liveness probe — never loads a model."""
    return {"status": "ok", "loaded_pairs": cache.loaded_pairs()}


@app.get("/languages")
def languages(request: Request, api_key: str | None = None) -> list[dict]:
    """Return the language list in LibreTranslate's shape."""
    require_api_key(request, api_key)
    return SUPPORTED_LANGUAGES


@app.get("/models")
def models(request: Request, api_key: str | None = None) -> dict:
    """Diagnostic endpoint: currently cached pairs."""
    require_api_key(request, api_key)
    return {
        "max_loaded_pairs": MAX_LOADED_PAIRS,
        "loaded_pairs": cache.loaded_pairs(),
    }


@app.post("/translate", response_model=TranslateResponse)
def translate(req: TranslateRequest, request: Request) -> TranslateResponse:
    """Translate a batch of strings from ``source`` to ``target``."""
    require_api_key(request, req.api_key)
    if req.source == req.target:
        return TranslateResponse(translatedText=list(req.q))
    if not req.q:
        return TranslateResponse(translatedText=[])

    try:
        pair = cache.get(req.source, req.target)
    except Exception as exc:
        LOG.exception("Failed to load pair %s-%s", req.source, req.target)
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported or unavailable language pair {req.source}-{req.target}: {exc}",
        ) from exc

    tokenizer = pair.tokenizer
    translator = pair.translator

    # MarianTokenizer tokenizes per source string into subword tokens;
    # CTranslate2 expects a list[list[str]] (one list of tokens per input).
    batched_tokens = [
        tokenizer.convert_ids_to_tokens(tokenizer.encode(s, add_special_tokens=True))
        for s in req.q
    ]
    results = translator.translate_batch(
        batched_tokens,
        beam_size=4,
        max_decoding_length=256,
    )

    decoded: list[str] = []
    for result in results:
        out_tokens = result.hypotheses[0]
        out_ids = tokenizer.convert_tokens_to_ids(out_tokens)
        decoded.append(tokenizer.decode(out_ids, skip_special_tokens=True))

    return TranslateResponse(translatedText=decoded)
