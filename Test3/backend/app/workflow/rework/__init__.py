"""Rework closed-loop domain (RW-01 onward).

Modules stay deliberately small and side-effect free unless explicitly named a
service: policy is pure, repository owns SQL, projection is read-only.
"""

from __future__ import annotations

__all__: list[str] = []