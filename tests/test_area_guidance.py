# Copyright (c) 2026 Chao Liu
# SPDX-License-Identifier: Apache-2.0

"""Path-gated Core Kernel and ARM64 area guidance and routing."""

from __future__ import annotations

from zephyr_reviewer.review.areas import (
    AREA_STAGES,
    append_area_guidance,
    area_guidance,
    detect_areas,
    has_arm64_code,
    load_area_prompt,
)
from zephyr_reviewer.review.pipeline import plan_specialists, specialist_message


def test_detect_areas_matches_core_kernel_and_arm64_paths():
    assert detect_areas(["kernel/sched.c"]) == ["core_kernel"]
    assert detect_areas(["include/zephyr/kernel.h"]) == ["core_kernel"]
    assert detect_areas(["include/zephyr/spinlock.h"]) == ["core_kernel"]
    assert detect_areas(["arch/arm64/core/mmu.c"]) == ["arm64"]
    assert detect_areas(["arch/arm64/core/vector_table.S"]) == ["arm64"]
    assert detect_areas(["include/zephyr/arch/arm64/timer.h"]) == ["arm64"]
    assert detect_areas(["drivers/interrupt_controller/intc_gicv3.c"]) == ["arm64"]
    assert detect_areas(["kernel/smp.c", "arch/arm64/core/smp.c"]) == ["core_kernel", "arm64"]


def test_detect_areas_ignores_unrelated_paths():
    for path in (
        "drivers/gpio/gpio_nrfx.c",
        "boards/nordic/nrf52840dk/nrf52840dk.dts",
        "subsys/bluetooth/host/hci_core.c",
        "subsys/net/ip/net_core.c",
        "arch/arm/core/fault.S",
        "arch/arm/core/cortex_a_r/cache.c",
        "soc/nxp/imx/imx9/imx93/a55/mmu_regions.c",
        "doc/kernel/index.rst",
    ):
        assert detect_areas([path]) == [], path
        for stage in ("intent", "logic", "concurrency", "hardware", "security"):
            assert area_guidance(stage, [path]) == "", (stage, path)


def test_area_guidance_is_stage_scoped_and_preserves_cache_prefix():
    opening = "PR #12345 diff summary"
    base_msg = specialist_message(opening, "logic")
    arm64_msg = append_area_guidance(base_msg, "logic", ["arch/arm64/core/mmu.c"])
    unrelated_msg = append_area_guidance(base_msg, "logic", ["drivers/gpio/gpio_foo.c"])

    # Unrelated PRs get byte-identical specialist messages (zero extra tokens).
    assert unrelated_msg == base_msg

    # Area guidance appends after the stage prompt, leaving the shared opening prefix intact.
    assert arm64_msg.startswith(base_msg)
    assert "Area guidance: ARM64 Backend" in arm64_msg

    # Non-targeted stages (such as coding_guidelines or build_config) do not load area prompts.
    assert area_guidance("coding_guidelines", ["kernel/mutex.c", "arch/arm64/core/mmu.c"]) == ""
    assert area_guidance("build_config", ["kernel/Kconfig", "arch/arm64/Kconfig"]) == ""
    assert area_guidance("hardware", ["kernel/sched.c"]) == ""
    assert "Area guidance: Core Kernel" in area_guidance("concurrency", ["kernel/sched.c"])


def test_plan_specialists_routes_arm64_to_hardware_and_security_without_changing_arm():
    assert has_arm64_code(["arch/arm64/core/vector_table.S"])
    assert not has_arm64_code(["arch/arm64/Kconfig"])

    arm64_stages = plan_specialists(["arch/arm64/core/vector_table.S"], "")
    assert "hardware" in arm64_stages
    assert "security" in arm64_stages
    assert "concurrency" in arm64_stages

    # Existing arch/arm/ behavior stays unchanged.
    assert plan_specialists(["arch/arm/core/fault.S"], "") == [
        "intent",
        "logic",
        "error_handling",
        "concurrency",
        "coding_guidelines",
    ]


def test_area_prompts_cover_key_kernel_and_arm64_checks():
    kernel_text = load_area_prompt("core_kernel")
    for must in (
        "held_mutexes",
        "z_try_abort_timeout()",
        "SYS_PORT_TRACING_*",
        "CONFIG_DEBUG",
        "k_timeout_t",
    ):
        assert must in kernel_text, must

    arm64_text = load_area_prompt("arm64")
    for must in (
        "128 bytes",
        "PTE_BLOCK_DESC_AP_RO",
        "SCTLR.C",
        "CONFIG_ASSERT=n",
        "arch/arm64/core/elf.c",
    ):
        assert must in arm64_text, must

    assert set(AREA_STAGES) == {"core_kernel", "arm64"}
