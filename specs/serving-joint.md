# Joint candidate approval and recovery

**Local result on 28 December 2026** — one promotion won four concurrent
requests. The approved predecessor survived a failed write. After a different
replacement committed, its caller died before acknowledgement. Recovery
confirmed the observed bytes and response with no second load. A third approval
restored the exact predecessor.

The [receipt](../docs/serving-joint-evidence.json) covers SQLite stores, the
Refinery registry and local loader, and the actual opt-in Core approval and
trust code. The inputs, signer, clock, approvals and completions are synthetic.
This exercise is isolated from the composition repository. It leaves
[the live decision](serving-decision.md) deferred.

## What was observed

| Observation | Independent check | Result |
| --- | --- | --- |
| Two locked evaluations | Each baseline and candidate pair used the same two held-out examples, source revisions, split and configuration. The two reports have different candidate bytes. | One budget, eight scripted attempts, zero unresolved. |
| Initial admission | Changed issuer, evidence, target or report rejected. Three mismatched signatures and three expired decisions rejected across the three grants. | No extra committed loads. |
| Install | Separate SQL reader checked loaded bytes, history and generation. The adapter answered `hello`. | Generation 1 returned `copper`, digest `bee47d63…`. |
| Concurrent replacement | A stale generation failed. Four independent database connections contended for the current generation. | One pending replacement. |
| Failed write | A fault inside the loader transaction rolled back its write. Readback and prediction still matched the installed bytes. | One committed load, `copper` unchanged. |
| Revocation and retention | Core trust was revoked before dispatch. Attempts to delete the report or replace policy bytes hit immutability guards. A separate injected read failure simulated each unavailable or changed binding. | No load, no active replacement. |
| Lost acknowledgement | A subprocess exited with code 93 after the replacement load. A fresh process saw an unknown outcome and independently read the database and prediction. | The second load returned `jade`, digest `d5318dd8…`. |
| False confirmation | Injected `copper` with the correct second digest during recovery, then removed the fault. | The first read stayed unknown. The true read settled without a reload. |
| Rollback | Denied stale generation. Verified the original approval and the new generation's signed decision over the same evidence. Read history, bytes and response again. | Generation 3 restored `copper` and the full first digest. The `jade` record remained historical. |

The failed replacement, revocation and evidence-fault branches use distinct
SQLite backups of the same pending operation. They do not feed a rejected or
revoked operation back into the successful path. The complete SHA-256 values
and Core receipt identities are in the receipt.

## Reproduce without a serving endpoint

Use Python 3.13 with SQLite JSON support, Git, Rust and an existing clean
[Core checkout](https://github.com/newdarwindev/runspindle-core/tree/735ed8fde33f2a336bf6646c4bab01c88c4cd39b)
at `735ed8fde33f2a336bf6646c4bab01c88c4cd39b`. Set `CORE` to its absolute
path. The Cargo dependency cache must already contain the packages pinned by
that checkout. Use a disposable target directory outside both checkouts.
The check refuses dirty Core source, a changed lockfile or a different commit.
No source files are copied into the dependency.

```sh
set -eu
test "$(git -C "$CORE" rev-parse HEAD)" = 735ed8fde33f2a336bf6646c4bab01c88c4cd39b
scratch=$(mktemp -d)
export CARGO_TARGET_DIR="$scratch/target"
(cd "$CORE" && cargo test --offline --locked --features candidate-approval --test candidate_approval)
rustfmt --edition 2021 --check tools/fixtures/serving_core.rs
python3 -B -m tools.serving_joint --core "$CORE" > "$scratch/normal.json"
python3 -BO -m tools.serving_joint --core "$CORE" > "$scratch/optimized.json"
cmp "$scratch/normal.json" docs/serving-joint-evidence.json
cmp "$scratch/optimized.json" docs/serving-joint-evidence.json
```

The harness builds only the pinned library and a temporary
[fixture](../tools/fixtures/serving_core.rs). Cargo runs offline and locked.
The parent blocks Python socket creation. SQL reads bypass registry status.
Each run gets fresh local stores. The same seed is public for reproducibility
and conveys no authority outside the disposable fixture. Anyone with the
source can reproduce these signatures. Independent owner approval, production
trust, remote target identity and provider inference remain untested.

## Why the historical H11 receipt stays separate

The [historical composition](https://github.com/newdarwindev/runspindle/tree/f0a16b9c2159766153fedbb7305d6279bdee6e99)
records Core `18b5d65392b176e1ab6c4b65ac27e941f530956c` and Refinery
`d86a720b0a41bbc8e2dfefb773348aaaa563961b`. Its serving scenario executes
the pinned Refinery code with a scripted authority. That composition predates
the Core approval pin used here. Reproduce in a separate, clean composition
checkout with its exact `components/refinery` gitlink materialized.

```sh
python3 -B -m tools.serving_hero
python3 -BO -m tools.serving_hero
python3 -B -m unittest discover -s tests -p test_serving_hero.py -v
```

Both modes repeated the historical scenario twice. Results matched apart from
the observation timestamp. Two tests passed. Eight scripted attempts covered
two paired held-out cases. Three loads restored `first` and retained `second`
as history. Forged approval, changed candidate, stale generation and denied
rollback caused zero extra loads. The false-acknowledgement mutation was
detected. The historical run and this new exercise each have their own
fixture budget. Neither supplies the matched live F14 ledger.

## Scope of the evidence

The pinned [lineage fixture](../tests/test_durable.py) uses twelve fictional
families, seed `seed-2` and a scripted exact-match provider. Its generic limits
are 200 calls, 2,000 tokens, 2,000 virtual milliseconds and 2,000 synthetic cost
units. The joint check requires exactly eight completed attempts and Core uses
an eight-call bound with zero provider spend. Scripted units have no monetary
value. The exercise contains no live optimizer, external monitor, real approver,
deployment or continuous health test. A separate composition pin, independently
controlled issuer and target, matched provider comparison and observed live
outputs remain prerequisites for H11.
