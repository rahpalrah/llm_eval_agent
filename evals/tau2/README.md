# tau2-bench: do EvalPlane's agent checks agree with an official answer key?

Business case: a customer-service agent calls tools (look up a booking, cancel an order, issue a
refund) under a written policy. Before trusting EvalPlane's agent checks (`l4.trajectory`,
`l4.outcome_state`, `l4.passk`, `l1.tool_args`, an `l3.binary_judge` policy judge) to gate releases,
measure how well their verdicts agree with a benchmark that already has an answer key: tau2-bench's
official per-trial reward. Same idea as a judge-vs-human agreement study.

## Data

tau2-bench (Sierra Research, MIT licence, https://github.com/sierra-research/tau2-bench). We replay
the published simulations `claude-3-7-sonnet-20250219_{airline,retail}_default_gpt-4.1-2025-04-14_4trials`:
the agent is claude-3.7-sonnet, the simulated customer is gpt-4.1.

| domain | tasks | trials | trials with reward 1 | official pass^1 / ^2 / ^3 / ^4 |
|---|---|---|---|---|
| airline | 50 | 200 | 100 | 0.500 / 0.410 / 0.375 / 0.360 |
| retail | 114 | 456 | 359 | 0.787 / 0.693 / 0.634 / 0.596 |

`build.py` uses the task definitions embedded in each results file, not `tasks.json` from `main`:
the embedded ones are what the recorded rewards were computed with (21 tasks differ in their gold
actions on `main`). Official reward here is DB match times COMMUNICATE (required strings said to the
customer); the action check is recorded but not part of the reward.

## Run

```bash
# raw files (35 MB, git-ignored, untrusted data: only ever json-parsed); build.py prints the
# full download commands if they are missing. Keep raw/LICENSE.
python -X utf8 evals/tau2/build.py        # items.json, observations.jsonl, evaluators.json
python -X utf8 -m pytest -q -s evals/tau2/test_offline.py   # no API, no LLM; -s prints the tables
python -X utf8 evals/tau2/run.py --api-url https://<api-host> --api-key <key> [--promote] [--concurrency 4]
python -X utf8 evals/tau2/run.py --api-url ... --api-key ... --report-only --run-id <id>
```

`run.py` seeds the evaluators and the frozen dataset `tau2-bench-replay` (reusing `evals/seed.py`),
creates one run with `epochs=4` and the 656 recorded observations (epoch = trial index), polls, and
writes `report.json` / `report.md`.

## Mapping

One item per task (`tau2-<domain>-<task id>`). `input` = the customer scenario, `context` = the
domain policy, `reference` = the gold actions (repeated identical reads collapsed: tau2 checks each
gold action on its own, the engine matches a multiset). Metadata carries the official per-trial
answers (`official_reward`, and per trial `db_match`, `communicate_met`, `actions_met`).
One observation per item x epoch: `trajectory` = every agent tool call as
`{tool, args, result (400 chars), error}`, `output` = the agent's final message, `final_state` below.

| evaluator | type | what it checks | official quantity it approximates |
|---|---|---|---|
| `tau2_trajectory` | `l4.trajectory` superset, exact args | every gold action occurs | the official ACTION check (identical, except `transfer_to_human_agents.summary` and `calculate.expression` are free text and ignored) |
| `tau2_trajectory_in_order` | `l4.trajectory` in_order | gold actions occur in gold order | none (stricter; tau2 ignores order) |
| `tau2_tool_args` | `l1.tool_args` | gold calls' args match (free text ignored); skipped for the 9 tasks with no gold actions | action check again |
| `tau2_outcome_writes` | `l4.outcome_state` | proxy for the final DB, see below | DB match |
| `tau2_outcome_db_check` | `l4.outcome_state` | official `db_check` passed through | DB match (circular) |
| `tau2_passk` | `l4.passk` k=4 | pass^4 estimator on the official trial counts (`metadata.n`, `metadata.c`) | pass^4 (circular, estimator check) |
| `tau2_policy_judge` | `l3.binary_judge` azure_openai, votes 1 | policy compliance of the whole conversation | none (informational) |

### outcome_state: what the recordings do and do not contain

The recordings contain **no final database**, only the official verdict
`reward_info.db_check.db_match`. tau2 computes it by replaying the gold write actions on a fresh DB
and hashing it against the agent's DB; the toolkits are not part of the download and are not run
here. So the true end state cannot be reconstructed. Two evaluators, both labelled for what they are:

- `tau2_outcome_writes` (the proxy, independent of the answer key). `final_state` holds the number
  of gold state-changing calls the agent did not make successfully (`n_missing_writes`) and the
  number of successful state-changing calls the agent made that are not in the gold
  (`n_unexpected_writes`); the evaluator expects 0 and 0. Failed calls (tool `error`) are not
  counted; a return's `item_ids` are compared as a set. The diff is computed in `build.py`, because
  an item has one `reference` and it is already the gold action list the trajectory evaluators need.
- `tau2_outcome_db_check` passes the official `db_match` through. It agrees with the DB part of the
  reward by construction; its only information is how much of the reward is DB (the rest is
  COMMUNICATE). Do not read it as an independent measurement.

### passk

`l4.passk` reads trials from `obs.output` or `case.metadata {n, c}`, not from the run's epochs (per-evaluator pass^k across epochs is now in the run summary, `summary.evaluators[name].pass_hat_k`), so
it can only be fed the official counts. `tau2_passk` therefore only checks the estimator. The
EvalPlane pass^1..4 in the report are computed per evaluator from its four per-epoch verdicts with the
same formula as the engine (`C(c,k)/C(n,k)`, cross-checked against `evalplane_engine.l4.passk` in the
test) and set next to the official pass^k.

### Policy judge

Scoped by `applies_to {cluster: tau2, policy_judge: true}` to 60 items (18 airline, 42 retail),
stratified by domain x number of passing trials (0, 1-3, 4), seed 7: 240 judge calls with `votes: 1`
(about 8k characters of conversation plus the 7 KB policy each). The judge reads `obs.output` only,
so for those 60 items `output` is the rendered conversation (customer, agent, tool calls with
truncated results) instead of just the final message; for all other items `output` is the final agent
message. Official reward is not a policy-compliance label, so there is **no calibration set**
(`calibration.json` is not generated, `run.py` does not calibrate). If the project enforces
`require_calibrated_judges`, the run is refused until the judge is calibrated some other way; the
agreement with reward in the report is informational.

## Offline results (`test_offline.py`, positive class = official reward 1, 656 trials)

| evaluator | accuracy | precision | recall | specificity | kappa |
|---|---|---|---|---|---|
| `tau2_outcome_writes` (proxy) | 96.6% | 98.2% | 96.9% | 95.9% | 0.921 |
| `tau2_outcome_db_check` (circular) | 98.8% | 98.3% | 100% | 95.9% | 0.971 |
| `tau2_trajectory` | 76.5% | 84.1% | 81.9% | 64.0% | 0.451 |
| `tau2_tool_args` (620 trials) | 76.9% | 85.4% | 80.9% | 67.7% | 0.470 |
| `tau2_trajectory_in_order` | 68.6% | 83.7% | 68.4% | 69.0% | 0.334 |

By domain, `tau2_outcome_writes` is 99.0% accurate on airline (kappa 0.980) and 95.6% on retail
(kappa 0.873). Disagreements are explained, not bugs:

- Trajectory/tool_args fail while the reward is 1 (83 trials): the agent reached the same DB without
  making every gold read, or by another route. The official action check fails on exactly these.
- Trajectory/tool_args pass while the reward is 0 (68 trials): the agent also made wrong or extra
  writes. A superset check does not see extra calls; the DB check does. This is why the outcome
  evaluators track the reward and the trajectory evaluators do not.
- `in_order` fails 62 more trials only because the agent made the gold calls in another order.
- All remaining outcome false passes (8): DB correct, but a required string was never said to the
  customer (COMMUNICATE). No state or trajectory check can see that.
- 14 `tau2_outcome_writes` false fails: 11 route differences (right result via another tool),
  3 where tau2's DB hash accepts a write ledger that differs from the gold (hash more lenient than an
  operation ledger, or the gold write is a no-op in tau2).

`tau2_trajectory` equals the official action check on all 656 trials except 14 where the only gold
calls missing are free-text `transfer_to_human_agents` / `calculate` (asserted in the test).
