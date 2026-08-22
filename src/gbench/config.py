"""Platform registry loading and adapter construction.

Credentials come only from the environment (or a git-ignored .env). Nothing in
this repo reads a secret from a tracked file, per the brief's section 10.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .adapters.base import GraphAdapter
from .adapters.bolt import BoltAdapter
from .adapters.falkor import FalkorAdapter

REPO_ROOT = Path(__file__).resolve().parents[2]


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env loader. Existing environment always wins, so CI and shell
    exports override the file rather than the other way round."""
    path = path or REPO_ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass
class PlatformSpec:
    key: str
    name: str
    adapter: str
    enabled: bool
    env: dict[str, str]
    defaults: dict[str, Any] = field(default_factory=dict)
    specs: dict[str, Any] = field(default_factory=dict)
    flavor: str = "neo4j"
    transport: str | None = None
    query_language: str = "Cypher"
    notes: str | None = None
    disabled_reason: str | None = None

    def _value(self, field_name: str) -> str | None:
        env_name = self.env.get(field_name)
        if env_name:
            val = os.environ.get(env_name)
            if val:
                return val
        default = self.defaults.get(field_name)
        return str(default) if default is not None else None

    def credentials_present(self) -> bool:
        """True when the env supplies enough to attempt a connection."""
        if self.adapter == "bolt":
            return bool(self._value("uri") and self._value("password"))
        if self.adapter == "falkor":
            return bool(self._value("host"))
        return False

    def missing_env(self) -> list[str]:
        needed = ("uri", "password") if self.adapter == "bolt" else ("host",)
        return [
            self.env[f] for f in needed
            if f in self.env and not os.environ.get(self.env[f])
        ]

    def build(self) -> GraphAdapter:
        if self.adapter == "bolt":
            return BoltAdapter(
                self.key,
                self._value("uri") or "",
                self._value("user") or "",
                self._value("password") or "",
                flavor=self.flavor,
                database=self._value("database"),
            )
        if self.adapter == "falkor":
            tls_raw = (self._value("tls") or "true").lower()
            return FalkorAdapter(
                self.key,
                self._value("host") or "",
                int(self._value("port") or 6379),
                self._value("password"),
                username=self._value("username"),
                tls=tls_raw in ("1", "true", "yes", "on"),
            )
        raise ValueError(f"unknown adapter type {self.adapter!r} for platform {self.key!r}")


@dataclass
class Registry:
    reference_tier: dict[str, Any]
    platforms: list[PlatformSpec]

    def get(self, key: str) -> PlatformSpec:
        for p in self.platforms:
            if p.key == key:
                return p
        raise KeyError(f"no platform {key!r}. Known: {[p.key for p in self.platforms]}")

    def selected(self, only: list[str] | None) -> list[PlatformSpec]:
        if only:
            return [self.get(k) for k in only]
        return [p for p in self.platforms if p.enabled]


def load_registry(path: Path | None = None) -> Registry:
    path = path or REPO_ROOT / "config" / "platforms.yaml"
    raw = yaml.safe_load(path.read_text())
    platforms = [
        PlatformSpec(
            key=p["key"],
            name=p.get("name", p["key"]),
            adapter=p["adapter"],
            enabled=bool(p.get("enabled", False)),
            env=p.get("env", {}) or {},
            defaults=p.get("defaults", {}) or {},
            specs=p.get("specs", {}) or {},
            flavor=p.get("flavor", "neo4j"),
            transport=p.get("transport"),
            query_language=p.get("query_language", "Cypher"),
            notes=p.get("notes"),
            disabled_reason=p.get("disabled_reason"),
        )
        for p in raw.get("platforms", [])
    ]
    return Registry(reference_tier=raw.get("reference_tier", {}) or {}, platforms=platforms)
