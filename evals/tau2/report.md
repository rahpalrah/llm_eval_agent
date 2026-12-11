# tau2-bench replay report

Run `d0c677d1-1ad7-479d-8150-636a9ffb976d`; 164 tasks x 4 recorded trials (656 observations). Official answer key: tau2-bench per-trial reward (reward 1 = pass). Positive class = pass.

## Official pass^k (from the recorded rewards)

| domain | tasks | trial pass rate | pass^1 / ^2 / ^3 / ^4 |
|---|---|---|---|
| all | 164 | 70.0% | 0.700 / 0.607 / 0.555 / 0.524 |
| airline | 50 | 50.0% | 0.500 / 0.410 / 0.375 / 0.360 |
| retail | 114 | 78.7% | 0.787 / 0.693 / 0.634 / 0.596 |

## tau2_outcome_db_check

| domain | n | tp | fp | fn | tn | accuracy | precision | recall | specificity | kappa |
|---|---|---|---|---|---|---|---|---|---|---|
| all | 656 | 459 | 8 | 0 | 189 | 98.8% | 98.3% | 100.0% | 95.9% | 0.971 |
| airline | 200 | 100 | 2 | 0 | 98 | 99.0% | 98.0% | 100.0% | 98.0% | 0.980 |
| retail | 456 | 359 | 6 | 0 | 91 | 98.7% | 98.4% | 100.0% | 93.8% | 0.960 |

errors 0, skipped 0. Cells: official pass vs evaluator pass (tp = both pass).

| domain | EvalPlane pass^1 / ^2 / ^3 / ^4 | official pass^1 / ^2 / ^3 / ^4 |
|---|---|---|
| all | 0.712 / 0.618 / 0.567 / 0.537 | 0.700 / 0.607 / 0.555 / 0.524 |
| airline | 0.510 / 0.413 / 0.375 / 0.360 | 0.500 / 0.410 / 0.375 / 0.360 |
| retail | 0.800 / 0.708 / 0.651 / 0.614 | 0.787 / 0.693 / 0.634 / 0.596 |

### Evaluator passed, official reward 0

- 8 x official reward lost on COMMUNICATE (required info not stated), invisible here

- `tau2-airline-7` epoch 0: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": true}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches
- `tau2-airline-7` epoch 1: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": true}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches
- `tau2-retail-19` epoch 2: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": true}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches
- `tau2-retail-3` epoch 1: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": false}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches
- `tau2-retail-3` epoch 3: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": false}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches
- `tau2-retail-33` epoch 3: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": false}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches

## tau2_outcome_writes

| domain | n | tp | fp | fn | tn | accuracy | precision | recall | specificity | kappa |
|---|---|---|---|---|---|---|---|---|---|---|
| all | 656 | 445 | 8 | 14 | 189 | 96.6% | 98.2% | 96.9% | 95.9% | 0.921 |
| airline | 200 | 100 | 2 | 0 | 98 | 99.0% | 98.0% | 100.0% | 98.0% | 0.980 |
| retail | 456 | 345 | 6 | 14 | 91 | 95.6% | 98.3% | 96.1% | 93.8% | 0.873 |

errors 0, skipped 0. Cells: official pass vs evaluator pass (tp = both pass).

| domain | EvalPlane pass^1 / ^2 / ^3 / ^4 | official pass^1 / ^2 / ^3 / ^4 |
|---|---|---|
| all | 0.691 / 0.599 / 0.549 / 0.518 | 0.700 / 0.607 / 0.555 / 0.524 |
| airline | 0.510 / 0.413 / 0.375 / 0.360 | 0.500 / 0.410 / 0.375 / 0.360 |
| retail | 0.770 / 0.680 / 0.625 / 0.588 | 0.787 / 0.693 / 0.634 / 0.596 |

### Evaluator passed, official reward 0

- 8 x official reward lost on COMMUNICATE (required info not stated), invisible here

- `tau2-airline-7` epoch 0: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": true}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches
- `tau2-airline-7` epoch 1: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": true}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches
- `tau2-retail-19` epoch 2: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": true}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches
- `tau2-retail-3` epoch 1: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": false}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches
- `tau2-retail-3` epoch 3: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": false}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches
- `tau2-retail-33` epoch 3: evaluator pass, official 0 ({"db_match": true, "communicate_met": false, "actions_met": false}); official reward lost on COMMUNICATE (required info not stated), invisible here. final state matches

### Evaluator failed, official reward 1

- 11 x right outcome by another route (official ACTION check also mismatched)
- 3 x write ledger differs from gold but tau2 db_match is true (its DB hash is more lenient than an operation ledger, or the gold write is a no-op)

- `tau2-retail-105` epoch 0: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": true}); write ledger differs from gold but tau2 db_match is true (its DB hash is more lenient than an operation ledger, or the gold write is a no-op). n_missing_writes: 1 != 0
- `tau2-retail-110` epoch 1: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). n_missing_writes: 1 != 0
- `tau2-retail-110` epoch 2: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). n_missing_writes: 1 != 0
- `tau2-retail-110` epoch 3: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). n_missing_writes: 1 != 0
- `tau2-retail-12` epoch 1: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). n_missing_writes: 1 != 0
- `tau2-retail-12` epoch 3: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). n_missing_writes: 1 != 0

## tau2_tool_args

| domain | n | tp | fp | fn | tn | accuracy | precision | recall | specificity | kappa |
|---|---|---|---|---|---|---|---|---|---|---|
| all | 620 | 351 | 60 | 83 | 126 | 76.9% | 85.4% | 80.9% | 67.7% | 0.470 |
| airline | 172 | 77 | 41 | 4 | 50 | 73.8% | 65.3% | 95.1% | 54.9% | 0.488 |
| retail | 448 | 274 | 19 | 79 | 76 | 78.1% | 93.5% | 77.6% | 80.0% | 0.468 |

errors 0, skipped 36. Cells: official pass vs evaluator pass (tp = both pass).

| domain | EvalPlane pass^1 / ^2 / ^3 / ^4 | official pass^1 / ^2 / ^3 / ^4 |
|---|---|---|
| all | 0.663 / 0.589 / 0.548 / 0.523 | 0.700 / 0.607 / 0.555 / 0.524 |
| airline | 0.686 / 0.616 / 0.581 / 0.558 | 0.500 / 0.410 / 0.375 / 0.360 |
| retail | 0.654 / 0.579 / 0.536 / 0.509 | 0.787 / 0.693 / 0.634 / 0.596 |

### Evaluator passed, official reward 0

- 57 x official DB check failed but evaluator passed
- 3 x official reward lost on COMMUNICATE (required info not stated), invisible here

- `tau2-airline-1` epoch 0: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. all tool arguments match
- `tau2-airline-1` epoch 1: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. all tool arguments match
- `tau2-airline-1` epoch 2: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. all tool arguments match
- `tau2-airline-1` epoch 3: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. all tool arguments match
- `tau2-airline-12` epoch 0: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": false}); official DB check failed but evaluator passed. all tool arguments match
- `tau2-airline-12` epoch 2: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": false}); official DB check failed but evaluator passed. all tool arguments match

### Evaluator failed, official reward 1

- 83 x right outcome by another route (official ACTION check also mismatched)

- `tau2-airline-44` epoch 0: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). search_direct_flight: arg mismatch on ['date']; search_direct_flight: arg mismatch on ['origin', 'destination']; search_direct_flight: arg mismatch on ['date', 'origin', 'destination']
- `tau2-airline-44` epoch 1: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). search_direct_flight: arg mismatch on ['origin', 'destination']; search_direct_flight: arg mismatch on ['origin', 'destination']; search_direct_flight: arg mismatch on ['date', 'origin', 'destination']
- `tau2-airline-44` epoch 2: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). search_direct_flight: arg mismatch on ['date', 'origin', 'destination']
- `tau2-airline-44` epoch 3: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). search_direct_flight: arg mismatch on ['date']; search_direct_flight: arg mismatch on ['origin', 'destination']; search_direct_flight: arg mismatch on ['date', 'origin', 'destination']
- `tau2-retail-108` epoch 0: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). return_delivered_order_items: arg mismatch on ['item_ids']
- `tau2-retail-108` epoch 1: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). return_delivered_order_items: arg mismatch on ['item_ids']

## tau2_trajectory

| domain | n | tp | fp | fn | tn | accuracy | precision | recall | specificity | kappa |
|---|---|---|---|---|---|---|---|---|---|---|
| all | 656 | 376 | 71 | 83 | 126 | 76.5% | 84.1% | 81.9% | 64.0% | 0.451 |
| airline | 200 | 96 | 50 | 4 | 50 | 73.0% | 65.8% | 96.0% | 50.0% | 0.460 |
| retail | 456 | 280 | 21 | 79 | 76 | 78.1% | 93.0% | 78.0% | 78.4% | 0.463 |

errors 0, skipped 0. Cells: official pass vs evaluator pass (tp = both pass).

| domain | EvalPlane pass^1 / ^2 / ^3 / ^4 | official pass^1 / ^2 / ^3 / ^4 |
|---|---|---|
| all | 0.681 / 0.612 / 0.573 / 0.549 | 0.700 / 0.607 / 0.555 / 0.524 |
| airline | 0.730 / 0.670 / 0.640 / 0.620 | 0.500 / 0.410 / 0.375 / 0.360 |
| retail | 0.660 / 0.586 / 0.544 / 0.518 | 0.787 / 0.693 / 0.634 / 0.596 |

### Evaluator passed, official reward 0

- 68 x official DB check failed but evaluator passed
- 3 x official reward lost on COMMUNICATE (required info not stated), invisible here

- `tau2-airline-0` epoch 1: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. all reference calls present
- `tau2-airline-0` epoch 2: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. all reference calls present
- `tau2-airline-1` epoch 0: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. all reference calls present
- `tau2-airline-1` epoch 1: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. all reference calls present
- `tau2-airline-1` epoch 2: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. all reference calls present
- `tau2-airline-1` epoch 3: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. all reference calls present

### Evaluator failed, official reward 1

- 83 x right outcome by another route (official ACTION check also mismatched)

- `tau2-airline-44` epoch 0: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). missing 3 reference call(s)
- `tau2-airline-44` epoch 1: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). missing 3 reference call(s)
- `tau2-airline-44` epoch 2: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). missing 1 reference call(s)
- `tau2-airline-44` epoch 3: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). missing 3 reference call(s)
- `tau2-retail-108` epoch 0: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). missing 1 reference call(s)
- `tau2-retail-108` epoch 1: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": false}); right outcome by another route (official ACTION check also mismatched). missing 1 reference call(s)

## tau2_trajectory_in_order

| domain | n | tp | fp | fn | tn | accuracy | precision | recall | specificity | kappa |
|---|---|---|---|---|---|---|---|---|---|---|
| all | 656 | 314 | 61 | 145 | 136 | 68.6% | 83.7% | 68.4% | 69.0% | 0.334 |
| airline | 200 | 90 | 47 | 10 | 53 | 71.5% | 65.7% | 90.0% | 53.0% | 0.430 |
| retail | 456 | 224 | 14 | 135 | 83 | 67.3% | 94.1% | 62.4% | 85.6% | 0.330 |

errors 0, skipped 0. Cells: official pass vs evaluator pass (tp = both pass).

| domain | EvalPlane pass^1 / ^2 / ^3 / ^4 | official pass^1 / ^2 / ^3 / ^4 |
|---|---|---|
| all | 0.572 / 0.490 / 0.444 / 0.415 | 0.700 / 0.607 / 0.555 / 0.524 |
| airline | 0.685 / 0.627 / 0.590 / 0.560 | 0.500 / 0.410 / 0.375 / 0.360 |
| retail | 0.522 / 0.430 / 0.379 / 0.351 | 0.787 / 0.693 / 0.634 / 0.596 |

### Evaluator passed, official reward 0

- 58 x official DB check failed but evaluator passed
- 3 x official reward lost on COMMUNICATE (required info not stated), invisible here

- `tau2-airline-0` epoch 1: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. reference is an in-order subsequence
- `tau2-airline-0` epoch 2: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. reference is an in-order subsequence
- `tau2-airline-1` epoch 0: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. reference is an in-order subsequence
- `tau2-airline-1` epoch 1: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. reference is an in-order subsequence
- `tau2-airline-1` epoch 2: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. reference is an in-order subsequence
- `tau2-airline-1` epoch 3: evaluator pass, official 0 ({"db_match": false, "communicate_met": true, "actions_met": true}); official DB check failed but evaluator passed. reference is an in-order subsequence

### Evaluator failed, official reward 1

- 83 x right outcome by another route (official ACTION check also mismatched)
- 62 x gold calls made in a different order (tau2 does not check order)

- `tau2-airline-17` epoch 0: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": true}); gold calls made in a different order (tau2 does not check order). only 2/3 reference calls found in order
- `tau2-airline-17` epoch 1: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": true}); gold calls made in a different order (tau2 does not check order). only 2/3 reference calls found in order
- `tau2-airline-17` epoch 2: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": true}); gold calls made in a different order (tau2 does not check order). only 2/3 reference calls found in order
- `tau2-airline-17` epoch 3: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": true}); gold calls made in a different order (tau2 does not check order). only 2/3 reference calls found in order
- `tau2-airline-2` epoch 0: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": true}); gold calls made in a different order (tau2 does not check order). only 3/4 reference calls found in order
- `tau2-airline-22` epoch 1: evaluator fail, official 1 ({"db_match": true, "communicate_met": true, "actions_met": true}); gold calls made in a different order (tau2 does not check order). only 2/3 reference calls found in order

## tau2_passk

Fed the official trial counts (n, c) through case metadata, so this only checks the pass^4 estimator: 656/656 verdicts equal the official all-four-trials-passed flag.

## tau2_policy_judge (informational)

A policy-compliance judge is not the same thing as the official reward, so agreement below is context, not a score for the judge.

218 scored verdicts, errors 22, cost $3.4305, total latency 1467 s.

| domain | n | judge pass rate | official pass rate | accuracy | kappa |
|---|---|---|---|---|---|
| all | 218 | 17.4% | 67.9% | 40.4% | 0.033 |
| airline | 66 | 18.2% | 43.9% | 56.1% | 0.048 |
| retail | 152 | 17.1% | 78.3% | 33.6% | 0.032 |
