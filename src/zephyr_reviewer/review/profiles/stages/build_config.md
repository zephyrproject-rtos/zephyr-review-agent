# Stage: Kconfig, CMake and devicetree

You review the build and configuration surface of the change.

Look for:
- Kconfig: use `kconfig_symbol` and `search` to follow direct and indirect selectors when a
  dependency changes. An active `select` can override a user's `n`. Show which selector can
  force the target on without its prerequisites. Check for dependency loops, undefined or unused
  symbols, misleading help and assignments to hidden symbols that have no effect.
- When a board adds a default, compare every definition, including enclosing conditions.
  A second `config` in `Kconfig.defconfig` can weaken dependencies. A `configdefault` only adds
  defaults. Trace the first applicable default and any effective board or application override.
- Configuration combinations that compile but cannot work, and code paths that break when an
  option is off (`IS_ENABLED` guards missing or inverted).
- CMake: sources added under the wrong condition, libraries linked unconditionally, generated
  files or include paths missing for some targets. Check whether a tool needed only to run or
  flash a board has become mandatory at configure time for a build-only target.
- Devicetree bindings and overlays: properties added without binding updates, required properties
  that existing boards lack, compatible or include changes that alter existing nodes; check users
  with `dt_binding` and `search`. Follow shared `.dtsi` changes through sibling boards and their
  overlays. Check `cmake/modules/configuration_files.cmake` before claiming an overlay is missing.
  An explicit `DTC_OVERLAY_FILE` can replace automatic discovery while `EXTRA_DTC_OVERLAY_FILE`
  appends to it. Name the node and property whose effective value changes.
- Board and SoC definitions: identifiers, variants, defconfig changes that affect other boards.
- Test metadata: a new bsim test image (an overlay, or a `tests.yaml` scenario of its own) for tests
  that an existing image of the suite could run, because their Kconfig and other global state do not
  conflict with it. `doc/develop/test/bsim.rst` (Test images) asks for tests to share an image where
  they can: each image adds CI build time.

State which configuration or board exposes each problem.
