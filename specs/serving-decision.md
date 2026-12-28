# Serving decision register

**Deferred.** A quality result, an approved artifact and a confirmed load answer
three different questions. A successful rollback also needs its own evidence.
The [historical register](../docs/serving-receipts.json) captures public source
references reviewed on 28 December 2026. Every source has a classification,
SHA-256, finding and gate links. Repeated references to a rehearsal describe
one observation. Issue and pull request digests cover the observed UTF-8 body.
Git file digests cover exact blob bytes at the linked commit. A later change to
an issue needs a new review.

| Scope | What the register establishes | Owner action still required |
| --- | --- | --- |
| [Refinery #9](https://github.com/newdarwindev/runspindle-refinery/issues/9), F14 | One upstream ledger shared by both downstream issues. Offline qualification and scripted completions exist. | Approve and reconcile the single bounded, matched quality comparison, safety and holdout controls. |
| [Refinery #134](https://github.com/newdarwindev/runspindle-refinery/issues/134) | Local dispatch, recovery and history tests exercise disposable stores. | Independently attest to approval, actual observed identity after restart, failed-load preservation and rollback on the exact scoped target. |
| [Refinery #10](https://github.com/newdarwindev/runspindle-refinery/issues/10), F15 | Uses F14 and the adapter by reference. | Witness attributed output, deny stale or unauthorized requests without effects, and separately qualify serving and rollback. |
| [Runspindle #25](https://github.com/newdarwindev/runspindle/issues/25), H11 | Uses the same F14 and F15 records. The historical composition predates the separate Core approval pin. | Verify the exact joint pins, shared accounting, independent approval and observed output through failure and recovery. |

The upstream planning envelope of USD 8 counts once. This review has a zero
API ceiling. Neither figure is a measurement. The fictional advice benchmark
has separate accounting and supplies none of the missing service evidence.

## Run the review

From the repository root with Python 3.13, run the following commands.

```sh
python3 tools/serving_decision.py
python3 -m unittest discover -s tests -p 'test_serving_decision.py' -v
python3 -O -m unittest discover -s tests -p 'test_serving_decision.py' -v
```

The first command prints the register and exits **78** for deferred. The
[pinned default snapshot](../contracts/serving-review-v1.fixture.json) represents
the absence of admitted evaluation receipts at the review cutoff. Missing cost
is null. Exit **2** means invalid input or a changed catalog. Review has no
accept, load, network or billing action. Even internally consistent references
need independent verification by the responsible humans.

For a new, separately authorized review, supply a sanitized, private regular
file and its independently obtained SHA-256 with `--snapshot FILE --sha256 HEX`.
No credential, raw response, prompt, feedback or personal identifier belongs
in a snapshot. Keep private receipts and outputs outside the repository.
Authorization and sanitization are conditions on the caller. Hashing binds
bytes and cannot establish the source's authority. Do not derive the expected
digest from an untrusted input at review time.

## Snapshot contract

The machine-readable field sets live in
[serving_decision.py](../refinery/serving_decision.py). The [synthetic test
builder](../tests/test_serving_decision.py) is a complete example. JSON must be
UTF-8, at most 262,144 bytes, have unique keys and exactly the specified fields.
Use lowercase hexadecimal SHA-256, UTC timestamps ending in `Z`, short opaque
aliases, nonnegative integer counts and integer microdollars. No floating point,
Boolean-as-integer, or negative amount is accepted.

- Keep the version, zero review ceiling, and explicit authorization and
  sanitization flags. Set the cutoff independently of observation times.
- A null scope means there is no admitted comparison. Otherwise bind baseline,
  candidate, predecessor, evaluation, policy, target and positive generation.
  The workload also pins dataset, split, cohort, held-out count, locked metric,
  configuration and model. Hash the complete scope and its workload subset
  separately using sorted compact JSON and UTF-8 as in `identity`.
- Each gate is null or references the exact scope, unique receipt, timestamp
  and a reported, denied or unknown status. The tool checks internal consistency
  only. A reported owner decision cannot act as a deployment command.
- Supply ordered, disjoint stage receipts. Include separate optimization and
  reflection overhead if incurred, then baseline, candidate, serving, failed
  replacement preservation and rollback. Cover retries within the appropriate
  stage total. Supply each receipt and test once. Repeated scope, shared
  evidence or a second run requires reconciliation outside this single snapshot.
- A measured trace requires a unique reference, test and model, timestamp,
  correct artifact for its role, both scope and workload bindings, input and
  output tokens, measured and cumulative microdollars. Cash may be null. Keep
  estimates, missing records and synthetic results explicitly classified.
  A duplicate, mismatched scope, future or regressing observation, missing pair,
  unknown accounting or discontinuous cumulative cost prevents an attributable
  total. Test and model aliases are hashed in output.

The register lists each stop reason and links every gate to prior observations.
An absent F14 comparison blocks downstream qualification. An available pair
alone leaves the serving, preservation, rollback and human gates open.
