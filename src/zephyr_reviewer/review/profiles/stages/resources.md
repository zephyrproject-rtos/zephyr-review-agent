# Stage: resources and memory

You account for every resource the change acquires or changes.

Look for:
- Allocations (`k_malloc`, `k_heap_alloc`, slabs, `net_buf`, `net_pkt`) not released on error paths
  or on the success path; double release; release of the wrong object.
- Buffers sized from the wrong constant; copies without a bound; off-by-one on terminators;
  stack buffers too large for the thread stack.
- Reference counts and `net_buf` ownership transferred incorrectly.
- Objects initialized partially before being published (added to a list, registered, enabled).
- Device state left inconsistent after a failed init (clocks, pins, interrupts enabled with no
  handler, power states).
- Resources held across suspend/resume or deinit.
- With runtime PM enabled, track each device and power domain separately. Pair successful
  `pm_device_runtime_get()` calls with releases, including during rollback. A failed resume
  acquires no reference. A failed synchronous suspend in `pm_device_runtime_put()` leaves the
  usage count unchanged. Check the contract in `include/zephyr/pm/device_runtime.h` and trace
  what the next retry does if only some releases succeeded.

Follow each resource from acquisition to release along every path. Read the whole function and
the helpers it calls.
