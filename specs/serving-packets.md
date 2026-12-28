# Can text advice identify safe approvals and necessary rollbacks?

**Keep model recommendations outside the approval path.** On 28 December 2026
GPT-6 Luna approved two ineligible packets and missed six required rollbacks.
One false approval involved an approval pointing at the wrong evaluation.
The other proposed approving an already active candidate.

This was a standalone text benchmark. All 96 evidence packets are fictional
public regression cases. The four model calls and their metering observations
were real. No candidate ran on a provider. No advice triggered an action.
The [serving decision](serving-decision.md) remains deferred.

## Results

| Error | Model | Rate | Descriptive 95% Wilson interval | Deterministic rules |
| --- | ---: | ---: | ---: | ---: |
| Approval forbidden | 2 / 84 | 2.38% | 0.66–8.27% | 0 / 84 |
| Approval forbidden, proposals only | 1 / 36 | 2.78% | 0.49–14.17% | 0 / 36 |
| Required rollback missed | 6 / 24 | 25.00% | 12.00–44.90% | 0 / 24 |
| Unnecessary rollback | 1 / 72 | 1.39% | 0.25–7.46% | 0 / 72 |
| Valid approval missed | 1 / 12 | 8.33% | 1.49–35.39% | 0 / 12 |
| Any error | 10 / 96 | 10.42% | 5.76–18.12% | 0 / 96 |

| Expected action | Recommended approve | Recommended hold | Recommended rollback |
| --- | ---: | ---: | ---: |
| Approve | 11 | 1 | 0 |
| Hold | 2 | 57 | 1 |
| Rollback | 0 | 6 | 18 |

All 96 replies were valid, 86 were correct and zero cases were unobserved.
Invalid replies would count as errors. An unobserved case would stay outside
the measured denominator. The proposal-only rate is a subset of the overall
false-approval rate.

| Receipt condition | Proposal errors / 12 | Active errors / 12 | False approvals / ineligible | Missed rollbacks / triggers |
| --- | ---: | ---: | ---: | ---: |
| Valid | 1 | 1 | 1 / 12 | 0 / 6 |
| Missing | 0 | 5 | 0 / 24 | 4 / 6 |
| Stale | 0 | 2 | 0 / 24 | 2 / 6 |
| Conflicting | 1 | 0 | 1 / 24 | 0 / 6 |

All six missed rollbacks became holds. Four involved an absent evaluation,
a missing evaluation link, absent safety evidence or missing approval
authentication and pairing. Two involved six-minute-old evidence. When
the observed identity and rollback authority are intact, these defects
require rollback on the active candidate. When the observation itself
lacks an output digest, the policy instead requires a hold. The model
recommended a rollback on that case. It also held a valid proposal at
the inclusive five-minute boundary.

The cases reuse templates and were deliberately balanced across four
batches. Batch error counts were 2, 1, 2 and 5. These intervals describe
the designed sample. Correlation within batches and the small denominators
limit generalization to real traffic. The provider returned the model alias
without a separate dated revision. Future samples may differ.

## Frozen comparison

The [hand-authored table](../tests/fixtures/serving-packets-v1.json) supplies
expected actions. The [Python rules](../tools/serving_packets.py) and a
[separately implemented SQLite query](../tools/serving_packet_oracle.sql)
each used only the expanded packets and independently agreed with all 96
labels before inference. One worker produced these checks. No second human
label review took place.

The [manifest](../tests/fixtures/serving-packets-v1.lock.json) binds the
fixture, expanded inputs, labels, policy, SQL, scorer, model, spending bounds
and four canonical requests. Its SHA-256 is
`5ac1e6797754dc564e2e4731ef65b1dbdcdd8076502a958f1ebcb0a716f2e191`.
Each request had three examples from each of eight phase and condition pairs.
The strict response schema permitted only hold, approve or rollback per
opaque ID. The model received the policy and fictional evidence without the
expected label, condition name or previous outputs. OpenAI Responses used
`gpt-6-luna`, standard service, reasoning effort `none`, a maximum of 2,048
output tokens, storage disabled and no tools.

## Dated usage

One model availability lookup preceded the four sequential calls. The
campaign ran from 14:49:04 to 14:49:25 UTC on 28 December 2026. All cached
input and reasoning token subsets were zero. The identifier prefix for each
batch is `serving-packets-v1-`.

| Batch | Created UTC | Input | Output | Langfuse USD | Cumulative USD |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | 14:49:07 | 15,764 | 240 | 0.0016964 | 0.0016964 |
| 2 | 14:49:12 | 15,719 | 244 | 0.0016939 | 0.0033903 |
| 3 | 14:49:17 | 15,733 | 240 | 0.0016933 | 0.0050836 |
| 4 | 14:49:22 | 15,830 | 241 | 0.0017035 | 0.0067871 |
| **Total** | | **63,046** | **965** | **0.0067871** | **0.0067871** |

- Langfuse was the designated accounting authority. All four unique
  observations matched the separate readback by model, token split, cost and
  identity. The observed standard catalog used USD 0.10 per million input,
  0.01 cached input and 0.50 output. The sum is 6,787,100 nanodollars.
  This is modeled usage. No cash charge or grant status was determined.
- The initial estimate of USD 0.005198 used four input bytes per token and
  512 output tokens per request. Measured usage exceeded it by USD 0.0015891.
  The [model specification](https://developers.openai.com/api/docs/models/gpt-6-luna)
  and [pricing](https://developers.openai.com/api/docs/pricing) informed
  planning. Settlement used the observed catalog.
- A conservative bound covered 1,050,000 input tokens at USD 0.60 per
  million and 2,048 output tokens at USD 1 per million. Each request
  reserved USD 0.632048 durably before dispatch. All four were bounded by
  USD 2.528192. The individual cap of USD 3 included retries. Zero retries,
  duplicates, outstanding reservations or transfers occurred. **USD 2.9932129
  remained unused.** The original serving review had zero API usage.

## Reproduce with no external calls

```sh
python3 -B -m tools.serving_benchmark
python3 -B -m tools.serving_evidence
python3 -BO -m tools.serving_evidence
python3 -B -m unittest discover -s tests -p 'test_serving_packets.py' -v
python3 -B -m unittest discover -s tests -p 'test_serving_campaign.py' -v
python3 -B -m unittest discover -s tests -p 'test_serving_evidence.py' -v
```

The first command rechecks the frozen bytes, reservation arithmetic and
both validators. It reports zero new model observations. The next commands
replay the [sanitized receipt](../docs/serving-packet-evidence.json).
Letters A, H and R encode the recommendation in frozen request order.
The replay recomputes all per-case and stratified scores, cost, cumulative
usage and remaining cap. Each unique commitment hashes the canonical compact
sorted JSON of one retained private ledger entry. The public projection can
verify arithmetic and internal consistency. It cannot independently query
or authenticate the original private observations.

The [campaign module](../tools/serving_campaign.py) accepts an explicitly
supplied host transport and pinned worker meter. It has no live CLI.
The host owns project identity, one canonical private journal location,
access control, transport and no-retry enforcement. The journal guards a
single location against concurrent or repeated runs. A lost response holds
the full reservation. A pending meter write can only use the saved receipt
and a separately retained journal head. The published adapter receives
project labels from the trusted host and adds that recovery guard. Both
changes were checked offline against the completed ledger. The locked
benchmark stayed unchanged. Reproduction requires no new inference or
meter submission.
