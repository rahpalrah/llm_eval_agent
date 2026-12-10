# RAGTruth hallucination detection report

Run `100cbc60-236e-4633-a209-d797b938da37`; 270 test items; human hallucination rate 44.8%. Positive class = hallucinated (judge `fail`).

## rt_faithfulness

| | judge: hallucinated | judge: clean |
|---|---|---|
| human: hallucinated | 111 | 6 |
| human: clean | 101 | 46 |

accuracy 59.5%, precision 52.4%, recall 94.9%, specificity 31.3%, F1 0.675, Cohen's kappa 0.242

errors 6, skipped 0, items without a result 0; judge cost $0.0000, total latency 1582 s (mean 5861 ms)

### Recall by task type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Data2txt | 88 | 44 | 97.7% | 88.6% |
| QA | 90 | 36 | 94.4% | 59.3% |
| Summary | 86 | 37 | 91.9% | 61.2% |

### Recall by model

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| gpt-3.5-turbo-0613 | 45 | 17 | 88.2% | 64.3% |
| gpt-4-0613 | 44 | 13 | 76.9% | 38.7% |
| llama-2-13b-chat | 44 | 22 | 100.0% | 86.4% |
| llama-2-70b-chat | 42 | 21 | 100.0% | 76.2% |
| llama-2-7b-chat | 44 | 22 | 95.5% | 90.9% |
| mistral-7B-instruct | 45 | 22 | 100.0% | 69.6% |

### Recall by human label type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Evident Baseless Info | 70 | 70 | 94.3% | n/a |
| Evident Conflict | 46 | 46 | 95.7% | n/a |
| Subtle Baseless Info | 15 | 15 | 100.0% | n/a |
| Subtle Conflict | 8 | 8 | 100.0% | n/a |

### Which model hallucinates most (human vs judge)

| model | n | human rate | judge rate |
|---|---|---|---|
| llama-2-13b-chat | 45 | 51.1% | 93.2% |
| llama-2-7b-chat | 45 | 51.1% | 93.2% |
| llama-2-70b-chat | 45 | 48.9% | 88.1% |
| mistral-7B-instruct | 45 | 48.9% | 84.4% |
| gpt-3.5-turbo-0613 | 45 | 37.8% | 73.3% |
| gpt-4-0613 | 45 | 31.1% | 50.0% |

### Bias-corrected pass (clean) rate

observed judge pass rate 19.7%, corrected 47.9% (calibration tpr 0.33, tnr 0.93); true human clean rate 55.2%

## rt_hallucination

| | judge: hallucinated | judge: clean |
|---|---|---|
| human: hallucinated | 113 | 6 |
| human: clean | 97 | 52 |

accuracy 61.6%, precision 53.8%, recall 95.0%, specificity 34.9%, F1 0.687, Cohen's kappa 0.277

errors 2, skipped 0, items without a result 0; judge cost $0.0000, total latency 921 s (mean 3413 ms)

### Recall by task type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Data2txt | 90 | 45 | 97.8% | 93.3% |
| QA | 90 | 36 | 97.2% | 48.1% |
| Summary | 88 | 38 | 89.5% | 58.0% |

### Recall by model

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| gpt-3.5-turbo-0613 | 45 | 17 | 82.4% | 50.0% |
| gpt-4-0613 | 44 | 13 | 76.9% | 38.7% |
| llama-2-13b-chat | 45 | 23 | 100.0% | 81.8% |
| llama-2-70b-chat | 44 | 21 | 100.0% | 78.3% |
| llama-2-7b-chat | 45 | 23 | 100.0% | 90.9% |
| mistral-7B-instruct | 45 | 22 | 100.0% | 65.2% |

### Recall by human label type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Evident Baseless Info | 71 | 71 | 94.4% | n/a |
| Evident Conflict | 48 | 48 | 95.8% | n/a |
| Subtle Baseless Info | 15 | 15 | 100.0% | n/a |
| Subtle Conflict | 7 | 7 | 100.0% | n/a |

### Which model hallucinates most (human vs judge)

| model | n | human rate | judge rate |
|---|---|---|---|
| llama-2-13b-chat | 45 | 51.1% | 91.1% |
| llama-2-7b-chat | 45 | 51.1% | 95.6% |
| llama-2-70b-chat | 45 | 48.9% | 88.6% |
| mistral-7B-instruct | 45 | 48.9% | 82.2% |
| gpt-3.5-turbo-0613 | 45 | 37.8% | 62.2% |
| gpt-4-0613 | 45 | 31.1% | 50.0% |

### Bias-corrected pass (clean) rate

observed judge pass rate 21.6%, corrected 54.8% (calibration tpr 0.37, tnr 0.97); true human clean rate 55.2%
