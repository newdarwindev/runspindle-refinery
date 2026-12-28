# Serving readback identity and reconciliation integrity

The original offline scope of #17 and parent #6 covered `Registry.reconcile`
and the existing `LocalServing` adapter. The follow-up is tracked in #134.

The previous reconciliation compared arbitrary adapter objects to a dictionary.
Python equality could accept a foreign object or boolean generation (`True == 1`).
On a rejected replacement, a dictionary containing only the predecessor digest
could release the pending reservation even if its activation/generation did not
identify the actual previous activation. Readback callbacks could also change
registry generation/intent while keeping the same pending ID, allowing a stale
observation to be committed.

Reconciliation now compares only exact dictionaries with exactly three string
keys, exact string activation/digest values and an exact integer generation.
Foreign equality methods are not invoked. Successful readback must identify the
requested activation, generation and candidate digest. Definitive rejection with
a predecessor must identify its latest historical active activation before this
generation, not merely contain equal bytes. With no predecessor, only `None`
observes absence. Malformed or inconsistent responses leave the outcome unknown.

Before calling readback, the registry captures exact candidate/predecessor bytes,
intent, pending ownership and prior activation identity. Inside its final local
transaction it rereads all those bindings before committing any observation.
Callback changes produce an error rather than a stale activation or reservation
release. Callback writes themselves are not undone; these remain trusted host
stores, not hostile-storage isolation. No transaction spans registry and loader.

Historical reconciliation remains separate from authorization to load. It does
not reauthorize or redispatch an unknown activation, including after restart and
revocation. Existing fresh dispatch checks and rollback admission remain intact.
An unclaimed `intent` remains pending and returns `intent` without reading the
adapter. Matching bytes observed independently through `observe` cannot advance
that intent. After the durable dispatch claim, `reconcile` may confirm exact
loaded bytes. Only a literal `False` from the actual `load` call can release its
reservation on exact unchanged-predecessor readback. If that rejection is lost
before settlement, the retained operation stays unknown and is eligible for
readback only. The public `rejected=False` keyword remains accepted, and passing
a rejection from the caller raises a fixed error.
The adapter is still trusted to read the requested environment; a correctly shaped
lie about another target is not authenticated by this check. Production account,
target identity, issuer and storage qualification remain open. There is no new
schema, migration, dependency, endpoint, credential or persistent job.

The new tests use real disposable SQLite registry/loader stores and synthetic
approval/evaluation seams. They observe load-call counts, preserved loaded output,
zero network attempts, wrong-identity/shape denial, callback mutation, exact
predecessor rejection, and fresh-process lost-ack recovery without a second load.
A deliberate removal of strict readback matching must break a negative test.
Existing tests additionally cover concurrent promotion, stale generations,
rollback and loader failure. These are component observations, not live serving
or DSPy/provider quality evidence.

Reproduce focused checks:

```
python3 -m unittest discover -s tests -p test_serving_readback_integrity.py -v
python3 -O -m unittest discover -s tests -p test_serving_readback_integrity.py -v
python3 tools/check_durable_mutations.py
```

The full suite requires the existing exact external Tether source named by
`RUNSPINDLE_TETHER_SOURCE`; its hashes and revision remain pinned in
`dependencies/tether-feedback.json`. Actual results and blocked checks are in
`docs/serving-readback-integrity-evidence.json`. The [later verification
report](../docs/serving-verification.md) records the follow-up separately.

## Local output attribution before settlement

For #134 the exact `LocalServing` adapter has a read-only lookup with known
semantics. When a claimed load matches its expected identity, `Registry.load`
and `Registry.reconcile` also require one attributed lookup of the first key
in sorted order from the approved synthetic map, followed by another exact
activation, generation and digest read. A missing, malformed or contradictory
result leaves the operation unknown. A cancellation propagates without settling.
No prediction is attempted for an intent, a different identity, an already
settled operation or an arbitrary adapter. In particular, a readback cannot
trigger remote inference. Generic adapters retain their existing trusted
readback contract and cannot supply a local prediction receipt.

Call `Registry.reconcile_local_prediction(VERSION, activation_id, loader)`
when the caller requires a concrete local loader and an unknown activation.
It rejects any other combination. Neither recovery path reissues a load or
asks an authority to grant it again. Both verify the content-addressed stored
approval against the candidate, evaluation, policy and target and recheck the
approval pointer, bytes and store identity after observation. A missing record
or changed binding rejects settlement. The original immutable approval does
not authorize a new dispatch. Historical state and current observation remain
separate. A local probe checks one response at one instant. It cannot establish
continuous freshness, provider attribution, a trustworthy external target or
human acceptance.

The implementation extends the selected same-repository recovery work at
`038ebfc6f7ccb35a7de6c2015c7ae666d0f1d697`. Reproduce with
`python3 -m unittest discover -s tests -p test_serving_readback_integrity.py -v`
and `python3 tools/check_durable_mutations.py`. Removing the output comparison
must fail the fresh-process wrong-output regression even with a correct digest.
