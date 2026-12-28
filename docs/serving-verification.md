# Serving verification · 28 December 2026

**Decision — defer serving and rollback.** The register found no admissible
matched live comparison. Local recovery checks passed. A separate model test
on fictional packets made ten errors. No paid serving, F14 rerun, deployment
or production change occurred.

The [tested source](https://github.com/newdarwindev/runspindle-refinery/commit/360c847ec6231b1e7869b98a6d6be173a71ad8ce)
is based on [c89a841](https://github.com/newdarwindev/runspindle-refinery/commit/c89a8416700140103b95f948cd6231ea29601e31).
The following publication commit adds only documents, navigation and status.
Review the [historical receipt catalog](serving-receipts.json), [joint
observations](serving-joint-evidence.json) and [standalone projections](serving-packet-evidence.json)
as separate evidence.

## Acceptance by dependency

| Dependency | Verified evidence | Still required |
| --- | --- | --- |
| [F14 · Refinery #9](https://github.com/newdarwindev/runspindle-refinery/issues/9) | The decision register records a single upstream comparison. The USD 8 figure is a planning envelope only. | One authorized, matched baseline and candidate comparison with complete usage, overhead, safety and leakage checks. No duplicate downstream run. |
| [Adapter · Refinery #134](https://github.com/newdarwindev/runspindle-refinery/issues/134) | Isolated pinned Core and SQLite integration passed. Actual local bytes, prediction, failure, restart, history and rollback were observed. A correct digest with wrong output stayed unknown. | Independently controlled issuer, trusted target observation, durable operational integration and independent qualification of the exact pins. |
| [F15 · Refinery #10](https://github.com/newdarwindev/runspindle-refinery/issues/10) | The local adapter preserved the predecessor on failure. Forged, revoked and stale requests caused no extra committed load. | Exact F14 evidence, independently scoped approval and explicit limits for a disposable provider target. Observe attributed inference at install, after failed replacement and after rollback. Independently count forbidden dispatches, witness recovery, and sign off serving and rollback separately. |
| [H11 · Runspindle #25](https://github.com/newdarwindev/runspindle/issues/25) | The pinned historical scenario reproduced. The new isolated pair used one synthetic budget. | An approved composition with exact component, provider, model, configuration, metric, split and cohort pins. Reconcile one F14/F15 ledger including optimizer, reflection, cancellation and retries. Verify live outcomes and limits jointly with [#157](https://github.com/newdarwindev/runspindle/issues/157) and [Refinery #132](https://github.com/newdarwindev/runspindle-refinery/issues/132). |

The historical snapshot preserves the original funding questions as of
14:12:55 UTC. The later standalone run used its own Langfuse accounting
authorization. Its four observations cannot satisfy a historical F14 or
serving trace. The [review contract](../specs/serving-decision.md) keeps missing
costs null and requires independent human verification even when references
are internally complete.

## Checks and observed results

Tested with CPython 3.13.18, SQLite 3.54.1, Rust and Cargo 1.94.1,
Ruff 0.14.5, mypy 1.18.2 and coverage.py 7.13.1. The host was macOS arm64.
The repository's [quality versions](../requirements-quality.txt) and
[Tether source hashes](../dependencies/tether-feedback.json) were pinned.
All counts refer to methods unless stated otherwise. Focused runs overlap
the repository suite.

| Check | Outcome |
| --- | --- |
| Decision and evidence | 26 sources verified, comprising 14 Git blobs and 12 public body snapshots. Thirteen gate records plus trace checks. Zero admitted comparisons. Normal and optimized output matched. Exit 78 for deferred, 2 on invalid input. Both acceptance commands returned 78. |
| Serving and rollback | 124 serving and schema tests plus 2 rollback rehearsal tests passed per mode. Zero failures, errors or skips. |
| Focused breakdown | 24 dispatch, 16 readback, 12 local schema, 9 observation, 7 row integrity, 4 rollback history, 8 joint witnesses, 12 review, 12 packet, 16 meter, 4 public replay and 2 rehearsal tests. |
| Negative controls | Detected 9/9 durable and 3/3 evaluation mutations. Removing the output comparison breaks the false-confirmation regression. Two local regression tests failed before the added repair. |
| Pinned Core | 7/7 approval tests passed with zero failures or ignored tests. Rust formatting and Clippy with warnings denied passed on the fixture. |
| Isolated Core and Refinery | Two repeated runs in each Python mode plus a release rerun per mode produced identical JSON. SHA-256 `91cb3bd5c5fc0602a6cae85ed4a3858fac15e4a91b2d0538d790da4664b2fb29`. |
| Historical H11 | 2/2 tests passed. Two repeats in each mode agreed apart from timestamp. The full live system remained blocked. |
| Real text evaluation | 86/96 correct. 2/84 false approvals and 6/24 missed rollbacks. Four unique reconciled observations, no retries. Langfuse modeled USD 0.0067871 of USD 3. USD 2.9932129 unused. No grant or cash inference. |
| Coverage | 1,096/1,138 added executable lines (96.3%) across eight Python serving modules. 1,537/1,625 statements covered in those modules overall. Excludes tests, Rust, SQL and the mutation driver. Separate child-process execution is outside this coverage count. |
| Static quality | All 15 changed Python files passed Ruff lint and formatting. Linux-target static checks passed for 171 Python files, with 419 previously recorded diagnostics and zero new ones. Native macOS reported one additional diagnostic already reproducible at the base. |
| Full native run | **Failed.** 999 discovered, 995 passed, 4 methods errored, 0 assertion failures, 0 skipped. Six error reports include three subcases in one method. |
| Other validation | Scaffold, reproducible inputs, hygiene, 18 artifact checks, 8-page paper and 8 figures, references, both mutation groups and report-only profiling passed. The manifest declares no distributable build. No remote CI or Linux runtime qualification is claimed. |

### Why native validation is red

The unchanged [Linux container launcher](../tools/dspy_x64_container_launcher.py)
uses `os.O_PATH` at line 153. On macOS this produces a mypy `attr-defined`
diagnostic and an `AttributeError` in four `CollectorFixtureTests` methods.
The affected cases check retained inode evidence, a foreign or missing file
descriptor, absent paths, and wrong filesystem, device or PID reuse. Running
the original collector module on the base and the branch reproduced the same
11 passes and 4 errored methods out of 15, with zero skips. The Linux-target
mypy check used `platform = linux`. It changes the type model only. No launcher,
test exclusion or quality baseline was changed.

The validation wrapper reports only the failing module's count on error.
A separate module-by-module run at [919550c](https://github.com/newdarwindev/runspindle-refinery/commit/919550c5d8fba0099fd743e78203a1d45f10e893)
accounted for all 995 methods in 91 modules (991 passed, 4 errored, 0 skipped).
The tested revision adds only the offline public replay, four passing tests and
two receipt files. The full validation command was run again at that revision.

## Reproduction

Use a clean checkout. Set `RUNSPINDLE_TETHER_SOURCE` to a local checkout of
[the exact Tether revision](https://github.com/newdarwindev/runspindle-tether/tree/1e8d2091c55dfad47fdc64ec2e73fcd946da9921).
Use the pinned quality dependencies in a dedicated environment. Run each
command from the Refinery root and record its exit code. The decision and
acceptance commands intentionally return 78 while deferred.

```sh
python3 tools/check_scaffold.py
python3 -B -m unittest discover -s tests -p 'test_*serving*.py' -v
python3 -BO -m unittest discover -s tests -p 'test_*serving*.py' -v
python3 -B -m unittest discover -s tests -p test_candidate_rollback_rehearsal.py -v
python3 -BO -m unittest discover -s tests -p test_candidate_rollback_rehearsal.py -v
python3 tools/check_durable_mutations.py
python3 tools/check_evaluation_mutations.py
python3 tools/serving_decision.py
python3 tools/acceptance_gate.py serving
python3 tools/acceptance_gate.py rollback
python3 -m tools.serving_benchmark
python3 -m tools.serving_evidence
python3 tools/static_quality.py
python3 tools/validate.py
```

The [joint runbook](../specs/serving-joint.md) gives the exact separate Core
and historical composition commands. The [readback contract](../specs/serving-readback-integrity.md)
describes what a one-key local prediction establishes. The [packet report](../specs/serving-packets.md)
includes the frozen protocol, per-call timestamps, costs, denominators,
uncertainty, disagreement analysis and offline replay. All reproduction here
is local. No new external model request, meter submission or service is needed.
