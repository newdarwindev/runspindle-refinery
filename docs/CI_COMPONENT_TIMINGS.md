# Refinery component timing and cache boundary

[Validation run 46191956574](https://github.com/newdarwindev/runspindle-refinery/actions/runs/46191956574)
spent 549 seconds in component checks and 34 seconds checking out the pinned
Tether source. Those historical GitHub step times cannot show which component
checks dominated or establish a speedup. The component now emits existing wall
and child CPU measurements by declared check identifier, without printing
subprocess logs or changing the required receipt.

The current Tether bridge checks the actual checkout's Git HEAD and the SHA-256
of each admitted source file; it executes neither stored bytecode nor an import
fallback. Keep those checks on every use. Read-only Git object reuse or a narrow
checkout may be worth testing separately: the reviewed pin's Tether directory
contains about 284 KB of tree file data versus about 29.9 MB for the full tree
(uncompressed Git tree sizes, not network transfer). Changing the workflow
would also change the exact workflow digest pinned by scaffold validation. This
patch does not update that trust boundary or add a cache writer.

Any future cross-run seed must be reviewed and scoped to the repository, seed
schema, exact guest image and tool closure, OS/architecture, Git format,
checkout path set, and exact Tether lock digest. Revalidate the commit and
admitted bytes on reuse. Fall back only to the existing exact checkout on a
miss. Never restore data/SQLite stores, model state, test verdicts, or receipts.
Compare ordinary cold and warm runs including seed and restore costs before
claiming savings.
