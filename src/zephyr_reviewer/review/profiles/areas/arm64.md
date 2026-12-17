## Area guidance: ARM64 Backend

This change touches the ARM64 architecture backend or GICv3 code. Apply these checks only where the
diff reaches them, and remember that any architecture manual rule not confirmed in the tree must be
marked `speculative`:

- **Exception vectors and assembly ABI**: each AArch64 vector slot in `vector_table.S` is limited to
  128 bytes (`0x80`); check worst-case `#ifdef` combinations (`CONFIG_EXTRA_EXCEPTION_INFO`,
  `CONFIG_ARM64_SAFE_EXCEPTION_STACK`, `CONFIG_FRAME_POINTER`, `CONFIG_FPU_SHARING`) for slot
  overflow. Verify 16-byte SP alignment, callee-saved register preservation, and `SPSR_ELx` /
  `ELR_ELx` handling across `.S` paths. When exception frame layouts change, check matching
  coredump/GDB stub decoders (such as `scripts/coredump/gdbstubs/arch/arm64.py`) and ensure stack
  unwinding validates against the target thread's own stack bounds.
- **MMU, XLAT tables, caches, and barriers**: distinguish structural vs. access-permission PTE bits
  (`PTE_BLOCK_DESC_AP_RO`, `PTE_SW_WRITABLE`, `MT_RO`, `MT_RW_AP_ELx`) on fault and demand-paging
  paths so read-only user pages cannot be dirtied or written. Check `SCTLR_ELx` (`M`, `C`, `I`)
  ordering (enabling the MMU without `SCTLR.C` makes translation table walks non-cacheable),
  `BASE_XLAT_LEVEL == 0` loop bounds, TLB maintenance ordering (`tlbi` followed by `dsb` and `isb`),
  and empty `zephyr,memory-region` arrays. Prefer driver `DEVICE_MMIO_*` mapping over hardcoding
  peripheral regions in SoC `mmu_regions.c`.
- **SMP secondary CPUs, IPIs, and GICv3**: per-CPU setup (debug, PMU, GICR, system registers)
  performed only on the boot CPU or gated by a single `initialized` flag leaves secondary CPUs
  unconfigured under `CONFIG_SMP`. Verify SGI/IPI dispatch still behaves safely with
  `CONFIG_ASSERT=n` (do not rely on an assert to prevent fallthrough to the wrong IPI handler). On
  SMP fatal/coredump paths, check how threads running on other CPUs are handled. Check GICv3/ITS
  public headers for backward-incompatible signature changes.
- **Relocations, headers, and shared Kconfig**: in ELF/llext relocation handlers
  (`arch/arm64/core/elf.c`), bounds checks must cover the full access width (for example, 8 bytes
  for 64-bit writes), not only the starting offset. Public `include/zephyr/arch/arm64/*.h` headers
  should have `extern "C"` guards; prefer `arch/common/Kconfig` over duplicating shared ARM options
  and `sys_csrand_get()` over `sys_rand_get()` for security keys such as PAC.
