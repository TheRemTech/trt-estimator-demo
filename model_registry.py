"""Models the estimator may offer.

Add a row to REGISTRY to offer a new model later. Local names show up
only when this computer lists them. Hosted names (grok and anything like
it) show up only when their key is already in the server environment.
The screen never asks for a key and never writes one.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

import qwen_ensure


DEFAULT_MODEL = "Qwen3.5-9B-Q4_K_M.gguf"

# Picker choice that builds with no model reading the scope (code read only).
# Testers pick it to check card and engine totals, then pick Qwen again to see
# whether Qwen reads the same scope the same way. Never the default.
MODEL_OFF = "off"


@dataclass(frozen=True)
class ModelSpec:
    name: str
    kind: str  # "local" or "hosted"
    env_key: str = ""


# One list. A new model is a new row, not a change scattered through the app.
REGISTRY: tuple[ModelSpec, ...] = (
    ModelSpec(DEFAULT_MODEL, "local"),
    ModelSpec("llama3.1:8b", "local"),
    ModelSpec("mistral", "local"),
    ModelSpec("llama3.2:3b", "local"),
    ModelSpec("qwen2.5:14b", "local"),
    ModelSpec("grok-4.5", "hosted", "XAI_API_KEY"),
    ModelSpec("grok-4.3", "hosted", "XAI_API_KEY"),
    ModelSpec("grok-4-fast", "hosted", "XAI_API_KEY"),
)


def _fetch_json(url: str, timeout: float) -> dict:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    return data if isinstance(data, dict) else {}


def _names_from_payload(data: dict) -> set[str]:
    names: set[str] = set()
    for row in data.get("data") or []:
        if isinstance(row, dict) and row.get("id"):
            names.add(str(row["id"]))
    for row in data.get("models") or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or row.get("model") or "")
        if not name:
            continue
        names.add(name)
        if name.endswith(":latest"):
            names.add(name[: -len(":latest")])
    return names


def probe_urls(environ: os._Environ[str] | None = None) -> list[str]:
    """Local servers this install might be talking to."""
    env = os.environ if environ is None else environ
    primary = str(env.get("ODS_LLM_URL") or "http://127.0.0.1:11434/v1").rstrip("/")
    urls = [
        primary + "/models",
        "http://127.0.0.1:4000/v1/models",
        "http://127.0.0.1:11434/api/tags",
    ]
    seen: list[str] = []
    for url in urls:
        if url not in seen:
            seen.append(url)
    return seen


def probe_local_models(
    *,
    timeout: float = 0.4,
    opener=None,
    environ: os._Environ[str] | None = None,
) -> set[str]:
    """Model names a local server actually reports. Empty when none answer."""
    fetch = opener or _fetch_json
    found: set[str] = set()
    for url in probe_urls(environ):
        try:
            data = fetch(url, timeout)
        except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError, ValueError):
            continue
        if isinstance(data, dict):
            found |= _names_from_payload(data)
    if DEFAULT_MODEL not in found and qwen_ensure.is_cold():
        #Qwen is asleep on purpose. It still counts as this computer's model; a Build wakes it.
        found.add(DEFAULT_MODEL)
    return found


def _listed(name: str, local_names: set[str]) -> bool:
    if name in local_names:
        return True
    stem = name[:-5] if name.lower().endswith(".gguf") else name
    folded = name.casefold()
    for got in local_names:
        text = str(got)
        if text == stem or text.casefold() == folded:
            return True
        if text.casefold().endswith("/" + folded) or text.casefold().endswith("\\" + folded):
            return True
        # llama-server often reports the file name inside a longer id.
        if folded in text.casefold() and (".gguf" in folded or ":" in name):
            return True
    return False


def available_models(
    *,
    environ: os._Environ[str] | None = None,
    local_names: set[str] | None = None,
) -> list[str]:
    """Models that can run on this install, in registry order.

 ``local_names`` skips the network probe. Tests pass it. The app passes
 the names ``probe_local_models`` just found.
 """
    env = os.environ if environ is None else environ
    if local_names is None:
        local_names = probe_local_models(environ=env)
    else:
        local_names = set(local_names)
    out: list[str] = []
    for spec in REGISTRY:
        if spec.kind == "hosted":
            if str(env.get(spec.env_key) or "").strip():
                out.append(spec.name)
        elif _listed(spec.name, local_names):
            out.append(spec.name)
    return out


def picker_choices(names: list[str]) -> list[str]:
    """What the Model menu lists: the working models, then Off, always last.

 With no working model the menu still lists Qwen (so Build shows the plain
 "Couldn't reach" note as before) and Off.
 """
    out = [n for n in names if n != MODEL_OFF] or [DEFAULT_MODEL]
    out.append(MODEL_OFF)
    return out


def is_off(name: str) -> bool:
    return str(name or "") == MODEL_OFF


def picker_default(names: list[str]) -> str:
    """Qwen when this computer has it. Otherwise the first working model."""
    if DEFAULT_MODEL in names:
        return DEFAULT_MODEL
    return names[0] if names else DEFAULT_MODEL


_DISPLAY_NAMES = {
    MODEL_OFF: "Off (no Qwen, code read only)",
    DEFAULT_MODEL: "Qwen 3.5 9B",
    "llama3.1:8b": "Llama 3.1 8B",
    "mistral": "Mistral",
    "llama3.2:3b": "Llama 3.2 3B",
    "qwen2.5:14b": "Qwen 2.5 14B",
    "grok-4.5": "Grok 4.5",
    "grok-4.3": "Grok 4.3",
    "grok-4-fast": "Grok 4 Fast",
}


def display_name(name: str) -> str:
    """The name on the model menu. The saved value stays the file name."""
    text = str(name or "")
    if text in _DISPLAY_NAMES:
        return _DISPLAY_NAMES[text]
    if text.lower().endswith(".gguf"):
        return text[:-5]
    return text


def unreachable_message(model_name: str) -> str:
    who = model_name or "That model"
    return (
        f"Couldn't reach {who}. "
        "Pick another model, or try Build estimate again."
    )
