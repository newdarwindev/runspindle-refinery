# Issue #132 offline evidence and remaining lane

At Refinery `origin/main` `d3799c2e1830bac08144d192a2cc00ef47ace6d2`, the exact
Tether source pinned by `dependencies/tether-feedback.json` was available at
`1e8d2091c55dfad47fdc64ec2e73fcd946da9921` in a clean local checkout.

The command recorded in `issue-132-durable-gepa-evidence.json` passed 36
component tests in 107.333 seconds. It exercises the held-out lifecycle and
adversarial harness oracles, including authority revocation, budget exhaustion,
unknown usage, held-out seal/tamper rejection, interrupted claims, cancellation,
replay denial and cleanup. These tests validate component orchestration and
the native runner's checks; they do not execute the native GEPA framework lane.

The actual-framework lane requires its prepared dependencies, Python 3.13.13,
Linux arm64 and exact Python image digest
`sha256:2d99ba6dc6a89d9a85e278d418f6cfbbf27a389482b69706019392dd22c4285f`.
The image is absent from the local Docker image store and the prepared closure
is absent from the checkout and designated build volume. The runner enforces
`--pull never`, `--network none`, read-only mounts and exact byte validation, so
there is no safe substitute image or implicit dependency fetch. Actual GEPA
compile/evaluation/replay, provider measurements and quality gains are not
claimed. Issue #132 remains open for the pinned native lane and independent
held-out evaluation requested by its acceptance criteria.
