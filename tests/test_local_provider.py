#!/usr/bin/env python3
"""Tests for the 'local' provider (on-host OpenAI-compatible model server)
and per-host engine overrides in the registry.

Usage:  python3 tests/test_local_provider.py
Exit 0 = all pass; prints PASS/FAIL per case.
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)
sys.path.insert(0, SRC)
sys.path.insert(0, os.path.join(SRC, "service"))
os.chdir(SRC)

import yaml  # noqa: E402
import openrouter as orp  # noqa: E402
import adapters.registry as registry  # noqa: E402

passed, failed = [], []


def check(name, cond, detail=""):
    (passed if cond else failed).append(name)
    print(("PASS " if cond else "FAIL ") + name
          + (f" — {detail}" if detail and not cond else ""))


spend_cfg = yaml.safe_load(open(os.path.join(SRC, "config", "spend.yaml")))

# Repo defaults unchanged: Mac behavior preserved.
check("repo default provider is supergrok",
      spend_cfg["routing"]["default_provider"] == "supergrok")
check("auto+hermes -> supergrok (repo config)",
      orp.resolve_provider({"provider": "auto"}, "hermes", spend_cfg)
      == "supergrok")
check("auto+goose -> openrouter (repo config)",
      orp.resolve_provider({"provider": "auto"}, "goose", spend_cfg)
      == "openrouter")
check("explicit local wins",
      orp.resolve_provider({"provider": "local"}, "opencode", spend_cfg)
      == "local")
check("explicit supergrok wins even on local host",
      orp.resolve_provider({"provider": "supergrok"}, "opencode",
                           {"routing": {"default_provider": "local",
                                        "provider_agnostic_engines":
                                        ["goose", "opencode"]}})
      == "supergrok")

# Local host config: default_provider=local routes auto to local, never paid.
local_cfg = yaml.safe_load(yaml.safe_dump(spend_cfg))
local_cfg["routing"]["default_provider"] = "local"
for engine in ("opencode", "goose", "hermes"):
    check(f"auto+{engine} -> local (local host)",
          orp.resolve_provider({"provider": "auto"}, engine, local_cfg)
          == "local")

# Local tier helpers.
check("local model menu from config",
      "muse-glimmer-1.5" in orp.local_model_menu(spend_cfg))
check("local default model",
      orp.resolve_local_model(spend_cfg) == "muse-glimmer-1.5")
check("local base url from config",
      orp.local_base_url(spend_cfg).endswith("/v1"))
check("local helpers tolerate missing tier",
      orp.local_model_menu({}) == [] and "/v1" in orp.local_base_url({}))

# Registry per-host overrides.
check("registry default unchanged without config",
      registry.select("auto", "coding")[0] == "hermes")
host_cfg = {"engines": {
    "hermes": {"enabled": False, "default": False},
    "grok-build": {"enabled": False},
    "codex": {"enabled": False},
    "opencode": {"default": True,
                 "lanes": ["general", "coding", "artifact", "research"]},
    "goose": {"lanes": ["general", "artifact", "research"]},
}}
check("local host auto coding -> opencode",
      registry.select("auto", "coding", host_cfg)[0] == "opencode")
check("local host auto artifact -> opencode",
      registry.select("auto", "artifact", host_cfg)[0] == "opencode")
check("local host explicit goose ok",
      registry.select("goose", "data", host_cfg)[0] == "goose")
try:
    registry.select("hermes", "coding", host_cfg)
    check("disabled engine with disabled fallback raises", False)
except RuntimeError:
    check("disabled engine with disabled fallback raises", True)

print(f"\n{len(passed)} passed, {len(failed)} failed")
sys.exit(1 if failed else 0)
