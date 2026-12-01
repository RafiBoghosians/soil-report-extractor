"""Small model client: Ollama today, any harness tomorrow.

Only `complete_json` is used by the pipeline. To run on AygiGen's harness or a
hosted model, implement the same function for that provider. Responses are
cached on disk by a hash of (model, prompt, schema, image), so evaluation runs
are repeatable and re-runs are free.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from . import tracing

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
DEFAULT_MODEL = os.environ.get("SOILX_MODEL", "qwen2.5vl:7b")
CACHE_DIR = Path(os.environ.get("SOILX_CACHE", ".cache/llm"))
# On hybrid laptop CPUs (performance + efficiency cores) using every thread makes
# llama.cpp wait for the slowest core: 16 threads gave 0.5 tokens/s, 12 gave 14.
NUM_THREAD = int(os.environ.get("SOILX_THREADS", "12"))


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal", "ollama"}


def is_local(url: str) -> bool:
    """True when the model server runs on this machine (or its compose network)."""
    return (urlparse(url).hostname or "") in LOCAL_HOSTS


@dataclass
class Usage:
    calls: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0


def _key(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:32]


def complete_json(system: str, prompt: str, schema: dict, model: str = DEFAULT_MODEL,
                  image=None, usage: Usage | None = None, num_ctx: int = 12288, redacted: bool = False) -> dict:
    """One model call, traced as llm.call: model, tokens, cache hit and time; never the prompt itself."""
    with tracing.span("llm.call", gen_ai__system="ollama", gen_ai__operation__name="chat", gen_ai__request__model=model,
                      gen_ai__request__temperature=0, soilx__redacted=redacted, soilx__endpoint_local=is_local(OLLAMA_URL),
                      soilx__prompt_chars=len(prompt), soilx__has_image=image is not None) as sp:
        own = Usage()
        out = _complete_json(system, prompt, schema, model, image, own, num_ctx, redacted, sp)
        tracing.set_attrs(sp, gen_ai__usage__input_tokens=own.prompt_tokens, gen_ai__usage__output_tokens=own.output_tokens,
                          soilx__model_seconds=round(own.seconds, 2), soilx__output_parsed="_unparsed" not in out)
        if usage:
            usage.calls += own.calls
            usage.prompt_tokens += own.prompt_tokens
            usage.output_tokens += own.output_tokens
            usage.seconds += own.seconds
        return out


def _complete_json(system, prompt, schema, model, image, usage: Usage, num_ctx, redacted, sp) -> dict:
    if not redacted and not is_local(OLLAMA_URL):
        # fail closed: report text leaves this machine only with personal data masked
        raise PermissionError(f"refusing to send unredacted report text to {urlparse(OLLAMA_URL).hostname}; set SOILX_REDACT=1")
    img_b64 = None
    if image is not None:
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        img_b64 = base64.b64encode(buf.getvalue()).decode()
    key = _key(model, system, prompt, json.dumps(schema, sort_keys=True), img_b64 or "")
    path = CACHE_DIR / f"{key}.json"
    tracing.set_attrs(sp, soilx__cache_key=key, soilx__cache_hit=path.exists())
    if path.exists():
        cached = json.loads(path.read_text(encoding="utf-8"))
        if usage:
            usage.calls += 1
            usage.prompt_tokens += cached.get("prompt_tokens", 0)
            usage.output_tokens += cached.get("output_tokens", 0)
            usage.seconds += cached.get("seconds", 0)
        return cached["response"]

    msg = {"role": "user", "content": prompt}
    if img_b64:
        msg["images"] = [img_b64]
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, msg],
        "format": schema,
        "stream": False,
        "options": {"temperature": 0, "seed": 7, "num_ctx": num_ctx, "num_predict": 6144, "num_thread": NUM_THREAD},
    }
    t0 = time.time()
    r = httpx.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=httpx.Timeout(1800))
    r.raise_for_status()
    data = r.json()
    # the model server's own compute time; wall-clock time also counts a sleeping laptop
    elapsed = data.get("total_duration", 0) / 1e9 or (time.time() - t0)
    text = data["message"]["content"]
    try:
        response = json.loads(text)
    except json.JSONDecodeError:
        response = {"_unparsed": text}
    record = {
        "model": model,
        "response": response,
        "prompt_tokens": data.get("prompt_eval_count", 0),
        "output_tokens": data.get("eval_count", 0),
        "seconds": round(elapsed, 1),
    }
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    if usage:
        usage.calls += 1
        usage.prompt_tokens += record["prompt_tokens"]
        usage.output_tokens += record["output_tokens"]
        usage.seconds += elapsed
    return response
