# Copyright (c) 2026 Chao Liu
# SPDX-License-Identifier: Apache-2.0

"""Path-gated area guidance for high-impact Zephyr domains.

Area prompts load only when a pull request touches matching paths, and are appended after the
stage prompt so the shared cache prefix (system prompt, tools and opening) stays identical across
specialists and unrelated pull requests pay zero extra tokens.
"""

from __future__ import annotations

import re
from importlib import resources

AREA_STAGES: dict[str, tuple[str, ...]] = {
    "core_kernel": ("intent", "logic", "concurrency", "security"),
    "arm64": ("intent", "logic", "concurrency", "hardware", "security"),
}

_CORE_KERNEL_PATHS = re.compile(
    r"^(kernel/|include/zephyr/(kernel(\.h|_structs\.h|_version\.h|/.*)|spinlock\.h|init\.h|syscall.*\.h)$)"
)
_ARM64_PATHS = re.compile(
    r"^(arch/arm64/|include/zephyr/arch/arm64/|"
    r"drivers/interrupt_controller/intc_gicv3|include/zephyr/drivers/interrupt_controller/gicv3)"
)
_ARM64_CODE_PATHS = re.compile(r"^(arch/arm64/|include/zephyr/arch/arm64/)")


def detect_areas(files: list[str] | None) -> list[str]:
    """Return the area prompt names applicable to the changed files, in stable order."""
    if not files:
        return []
    matched: list[str] = []
    if any(_CORE_KERNEL_PATHS.search(f) for f in files):
        matched.append("core_kernel")
    if any(_ARM64_PATHS.search(f) for f in files):
        matched.append("arm64")
    return matched


def has_arm64_code(files: list[str]) -> bool:
    """True when the change touches ARM64 architecture C, header or assembly sources."""
    return any(_ARM64_CODE_PATHS.search(f) and f.endswith((".c", ".h", ".S")) for f in files)


def load_area_prompt(name: str) -> str:
    return resources.files("zephyr_reviewer.review").joinpath(f"profiles/areas/{name}.md").read_text(encoding="utf-8")


def area_guidance(stage: str, files: list[str] | None) -> str:
    """Path-gated domain guidance for a specialist stage, or empty when no area applies."""
    blocks = [load_area_prompt(area).strip() for area in detect_areas(files) if stage in AREA_STAGES.get(area, ())]
    return "\n\n".join(blocks)


def append_area_guidance(message: str, stage: str, files: list[str] | None) -> str:
    """Append path-gated area guidance after a specialist prompt, keeping the shared opening prefix intact."""
    extra = area_guidance(stage, files)
    return f"{message}\n\n{extra}" if extra else message
