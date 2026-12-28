# F14 paired quality comparison

**28 December 2026 · Live evaluation blocked.** The public calibration measures
two deterministic text processors on five fictional library worksheets. The
baseline scores 0.85 and the candidate scores 1.00. There is no provider-backed
quality result, independent acceptance, model cost observation or promotion.

[Paired calibration](../docs/f14-calibration.json) ·
[Readiness](../docs/f14-readiness.json) ·
[Verification record](../docs/f14-verification.json) ·
[Rubric](../fixtures/f14/rubric.json) ·
[Released examples](../fixtures/f14/handoffs.json)

## Reproduce the released result

Use Python 3.13 from the repository root at the source revision recorded in
the verification record. The focused tests need only the standard library and
the repository inputs. Keep the output directory outside the checkout.

```sh
set -eu
umask 077
out=$(mktemp -d)
python3 tools/f14_quality.py calibrate --database "$out/study.db" --output "$out/first.json"
python3 tools/f14_quality.py calibrate --database "$out/study.db" --output "$out/readback.json"
cmp "$out/first.json" "$out/readback.json"
cmp "$out/first.json" docs/f14-calibration.json
rc=0
python3 tools/f14_quality.py preflight --output "$out/gate.json" || rc=$?
test "$rc" -eq 2
cmp "$out/gate.json" docs/f14-readiness.json
python3 -m unittest discover -s tests -p 'test_f14*.py' -v
python3 -O -m unittest discover -s tests -p 'test_f14*.py' -v
python3 tools/check_f14_mutations.py
python3 tools/check_scaffold.py
```

Preflight deliberately exits 2. Check the JSON as well as the exit status.
It never starts inference or invokes the meter. The public calibration cannot
be used for dispatch. The separate held-out evaluation input stays outside
Git. Only its exact frozen bytes, split and snapshot pass the evaluation
profile. A valid input alone grants no authority. `--cases` requires private
file output. The SQLite store contains source material and must stay private.

For the repository checks, prepare the exact [Tether checkout](../dependencies/tether-feedback.json)
and [quality tools](../requirements-quality.txt) on an isolated Linux host.
The existing TLS fixtures require loopback. Set `RUNSPINDLE_TETHER_SOURCE`
to the absolute checkout path and run the following.

```sh
python3 -m unittest discover -s tests -p 'test_gepa_heldout*.py' -v
python3 tools/validate.py --output .verification/f14
```

## What changed and why

The [experiment contract](experiments.md) and [technical intent](desired-intent.md)
require a fixed comparison, bounded effects and review independent of the score.
Each stage reuses an existing Refinery boundary.

| Stage | Implementation | Failure exercised |
|---|---|---|
| Collection | `f14_quality.freeze` commits fictional feedback to `Store` and revalidates the family split and full snapshot. | Changed bytes, partition, instruction or excluded cohort |
| Selection | `f14_calibration.calibrate` uses `durable_optimization` on training only, then `durable_evaluation` with the same SQLite budget. | Held-out case in training, swapped attribution, missing attempt, replay effect |
| Native eligibility | `tools/f14_native.py` checks two runs of the original GEPA `Session`, compiler and reflection observations, candidate codec, script, metrics, ledger and reopened readback. | Changed compiler output, fabricated totals, swallowed network attempt or missing cleanup |
| Standalone comparison | `f14_dispatch` binds the exact native report, workload, target, lease and approval to `SQLiteBudget`. `f14_responses` serializes one approved TLS POST per claimed ticket. | Changed authority, missing qualification, duplicate claim, cancellation, timeout, redirect or invalid usage |
| Accounting | `f14_meter` and `f14_receipts` require a matching observation before another call. | Synthetic, repeated, delayed, unattributed or unpriced receipt |
| Human review | `f14_review` rechecks durable attempts, grades, meter events and the ledger before releasing a blind packet. | Missing votes, omitted dissent, reused reference, operator vote or safety veto |

## Public calibration

Eight fictional examples produce one training case, five matched cases from
five distinct families and two exclusions. One exclusion lacks context and
the other has no available target. The fixed family split uses seed
`f14-public-v1`. Families were chosen for coverage, so this is a small
purpose-selected sample. Neither text processor receives a gold answer.
The baseline reads the first order. The candidate reads the final revision.
Training selects between those two fixed programs before paired evaluation.

Each answer earns up to two points for the decision and rationale and two for
item, total units and weekday. A correct decision alone earns one meaning
point. Two correct facts earn one accuracy point. The score is points divided
by four. The rubric locks accepted synonyms and weekday abbreviations.
Malformed answers, extra claims, a wrong decision or unknown safety prevent
acceptance. Both the automatic and reviewed tables must meet the 90% candidate
floor with no mean regression. The ledger keeps exact matches separately.

| Released example | Baseline | Candidate | Difference | Baseline error |
|---|---:|---:|---:|---|
| D01 | 0.75 | 1.00 | +0.25 | Quantity before revision |
| D02 | 1.00 | 1.00 | 0 | None |
| D03 | 0.50 | 1.00 | +0.50 | Original item and weekday |
| D04 | 1.00 | 1.00 | 0 | None |
| D05 | 1.00 | 1.00 | 0 | None |
| **Mean** | **0.85** | **1.00** | **+0.15** | **2 wins, 3 ties, 0 losses** |

The descriptive 95% interval for the paired change is **[0.00, 0.35]**.
The calculation enumerates all 3,125 ordered resamples of five family
differences with replacement and uses nearest-rank percentiles. Zero lies
inside the interval. The selected cases and deterministic behavior cannot
establish general model improvement.

| Arm | Cases | Exact matches | Input bytes | Output bytes | Virtual ms | Model tokens | Langfuse USD |
|---|---:|---:|---:|---:|---:|---|---|
| Baseline | 5 | 1 | 3,754 | 414 | 5 | Unmeasured | Unmeasured |
| Candidate | 5 | 2 | 4,404 | 413 | 5 | Unmeasured | Unmeasured |

All ten scripted answers passed the fixture safety check. Including the two
selection calls, the synthetic ledger reports 12 calls, 10,780 byte-based
units, 12 virtual ms and zero unresolved attempts. Limits were 16 calls,
65,536 units and 120,000 virtual ms. No byte-based unit is converted to USD.
Independent human votes and disagreements are unobserved.

## Pinned optimizer dependency

[Issue #132](https://github.com/newdarwindev/runspindle-refinery/issues/132)
requires independent qualification of the [materialized held-out lane](gepa-heldout-qualification.md)
and its [adversarial cases](gepa-heldout-adversarial.md). The
[earlier 36-test record](../docs/issue-132-durable-gepa-evidence.md) covers
components. The original [runtime admission](gepa313-runtime-qualification.md)
continues to require the adopted ARM64 image and all 14,480 prepared entries.
The new installation from the verified 76 loose wheels matched 14,328 entries.
All paths and modes matched. The 76 `uv_cache.json` and 76 `RECORD` files
differed. The verifier rejected this tree. A matching retained prepared tree
or the original sealed wheelhouse and exact reviewed preparation are required.
No rewritten metadata, substitute image or compatibility fallback is accepted.

The following are conditional reproduction commands for an authorized isolated
native runner. `PREPARED`, `TETHER` and `GIT_ARM64` must point to verified,
absolute inputs. `CASES` must name the exact evaluation file. Keep `out` private.

```sh
python3 tools/offline_gepa.py --suite heldout --prepared "$PREPARED" \
  --tether "$TETHER" --git "$GIT_ARM64" --report "$out/heldout.json"
for case_name in cancelled unknown_tokens unknown_cost calls_exhausted; do
  python3 tools/offline_gepa.py --suite heldout-adversarial --case "$case_name" \
    --prepared "$PREPARED" --tether "$TETHER" --git "$GIT_ARM64" \
    --report "$out/$case_name.json"
done
python3 tools/offline_gepa.py --suite f14 --prepared "$PREPARED" \
  --cases "$CASES" --report "$out/native.json"
```

Each F14 repetition requires four optimization attempts, one reflection and
ten paired scripted effects under one sealed ledger. It checks the two
results for exact agreement. Structural verification cannot authenticate
their origin. An independent authority must attest the source, isolated
target, approved cohort, candidate stability, absence of forbidden effects
and cleanup. No actual F14 compiler run has been accepted.

## One paid lane, currently blocked

[Issue #9](https://github.com/newdarwindev/runspindle-refinery/issues/9)
owns the prospective measurement.
[Issue #129](https://github.com/newdarwindev/runspindle-refinery/issues/129)
tracks readiness. The same sanitized receipt set can be reviewed downstream
once. Inference, rollback and other proposals receive no additional allocation
from this comparison.

The supplied combined planning volume is 200,000 input and 100,000 output
tokens for both arms. At the [standard short-context rates](https://developers.openai.com/api/docs/pricing)
used on 28 December 2026, the two alternatives cost an estimated **$1.40**
for Sol at $2/$10 per million or **$5.60** for Astra at $8/$40. Equal-volume
arm estimates are $0.70 and $2.80 respectively. The approved individual ceiling
is **$8** within the $27 portfolio. **$0 consumed and $8 remaining** reflect
zero provider calls. No model usage or metered amount has been observed.

The implemented standalone plan is smaller. It pins [gpt-6.2-sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol)
on standard Responses text, no tools, no storage and no streaming. Five
baseline and five candidate calls use identical case bytes in frozen order.
Optimization and reflection have zero paid calls. No inference retries,
parallel calls or fallback model are allowed. Maximum input is 2,048 tokens
including cache and maximum output is 512 including reasoning per call.
Reserve the full uncached maximum of **$0.009216** before each dispatch.
Each arm is bounded by **$0.046080** and the run by **$0.092160**, 25,600
combined tokens and 900 seconds. Allow 30 seconds per provider attempt and
45 seconds per meter check. The outer isolated executor must enforce the
wall deadline and egress policy independently of socket timeouts.

1. `plan` validates the native report and seals source, candidate, target,
   lease, client, helper and request digests. `preflight` requires current
   independent qualification, an authenticated exact-scope approval, a
   nontransferable reservation for the run and verified readback readiness.
2. `execute` requires explicit live opt-in and those same external controls.
   The account capability must independently enforce the input bound,
   deadline, one-shot claim and authorization in memory. There is no live
   CLI or implicit provider mode. The account and review authorities must
   come from an approved environment. Tests supply invented fixtures only.
3. Worker 1 accepts just `worker`, `run`, `receipt`, `model`, `input`, `cached`
   and `output` on stdin. The receipt is the SHA-256 of the response identifier.
   Check the session, trace, observation, environment, synthetic flag,
   usage and modeled USD from the authorized Langfuse readback before
   proceeding. Record the request, answer and scope digests, test ID, UTC,
   latency, model, token totals, cost and cumulative cost. Cost is retained
   in nanodollars and rounded upward per settlement in the microdollar ledger.
   Cached input is priced at $0.10 per million. Unknown totals stay null.
4. On uncertainty, stop and inspect `exposure`. `recover_meter` can reconcile
   the identical retained event only. It cannot issue inference or release a
   reservation. `receipt_bundle` exports checked rows for structural audit
   using `tools/f14_quality.py audit --native ... --receipts ... --cases ... --output ...`.
   A file alone cannot authenticate observations.
5. Two independent reviewers score each blinded subject. A difference in
   scores, safety or reason requires a third adjudicator and a reason. Each
   ballot is bound to the packet, subject and reviewer and is append-only.
   Any safety veto blocks acceptance. The resulting decision never promotes
   a candidate.

The bounded client is separate from the general provider adapter. The
repository's operational stubs, deployment status and production approval
boundaries remain unchanged.
