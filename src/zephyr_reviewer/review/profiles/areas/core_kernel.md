## Area guidance: Core Kernel

This change touches Zephyr core kernel code. Apply these checks only where the diff reaches them,
and verify every claim against the code in the tree:

- **SMP lock and wait-queue invariants**: every list or state field mutated on a lock path (such as
  `held_mutexes`, wait queues, or thread state) must hold the same lock on every unlock, abort, and
  traversal path. In priority-inheritance chains, check that boost priority is recomputed per link
  so boosting does not lower a deeper owner.
- **Internal helper contracts and IPI safety**: verify the exact return-value semantics of internal
  primitives (`z_try_abort_timeout()`, `z_pend_curr()`, `z_swap()`) before inverting or gating on
  their status, especially under `CONFIG_SMP`. Flag spin-waiting inside an ISR or cross-CPU IPI path
  where two CPUs can wait on each other and deadlock.
- **Header dependency cycles and instrumentation**: watch for circular includes between `kernel.h`,
  `kernel_structs.h`, `spinlock.h`, `system_timer.h` and `arch/*/arch.h`. Changes to core
  synchronization primitives or kernel objects must not drop `SYS_PORT_TRACING_*` hooks or
  `CONFIG_OBJ_CORE` tracking.
- **Kernel API and Kconfig conventions**: blocking IPC APIs should take a `k_timeout_t` parameter
  rather than blocking unconditionally. Check Kconfig gating (`CONFIG_DEBUG` controls compiler
  optimization; runtime checks belong under `CONFIG_ASSERT` or dedicated options). Keep internal
  helpers out of public headers (`include/zephyr/kernel.h`) and avoid duplicating core IPC paths when
  existing accessors or shared helpers apply.
- **Cross-cutting design scope**: for new synchronization primitives, scheduler hot-path overhead,
  or changes to initialization or arch-switch contracts, note whether the change preserves
  cross-architecture portability and whether incremental commits stay buildable. Do not flag
  intentional lockless reads or fast-path idioms without showing a concrete broken interleaving.
