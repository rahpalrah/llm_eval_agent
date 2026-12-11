# RAGTruth hallucination detection report

Run `5c90038f-058f-42bb-b526-be363b97b698`; 270 test items; human hallucination rate 44.8%. Positive class = hallucinated (judge `fail`).

## rt_faithfulness

| | judge: hallucinated | judge: clean |
|---|---|---|
| human: hallucinated | 61 | 56 |
| human: clean | 33 | 114 |

accuracy 66.3%, precision 64.9%, recall 52.1%, specificity 77.6%, F1 0.578, Cohen's kappa 0.303

errors 6, skipped 0, items without a result 0; judge cost $2.2141, total latency 1637 s (mean 6063 ms)

### Recall by task type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Data2txt | 88 | 44 | 38.6% | 25.0% |
| QA | 89 | 36 | 80.6% | 32.1% |
| Summary | 87 | 37 | 40.5% | 10.0% |

### Recall by model

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| gpt-3.5-turbo-0613 | 43 | 16 | 25.0% | 7.4% |
| gpt-4-0613 | 44 | 13 | 7.7% | 9.7% |
| llama-2-13b-chat | 43 | 22 | 63.6% | 33.3% |
| llama-2-70b-chat | 44 | 21 | 66.7% | 47.8% |
| llama-2-7b-chat | 45 | 23 | 69.6% | 22.7% |
| mistral-7B-instruct | 45 | 22 | 54.5% | 21.7% |

### Recall by human label type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Evident Baseless Info | 71 | 71 | 57.7% | n/a |
| Evident Conflict | 45 | 45 | 48.9% | n/a |
| Subtle Baseless Info | 15 | 15 | 73.3% | n/a |
| Subtle Conflict | 8 | 8 | 25.0% | n/a |

### Which model hallucinates most (human vs judge)

| model | n | human rate | judge rate |
|---|---|---|---|
| llama-2-13b-chat | 45 | 51.1% | 48.8% |
| llama-2-7b-chat | 45 | 51.1% | 46.7% |
| llama-2-70b-chat | 45 | 48.9% | 56.8% |
| mistral-7B-instruct | 45 | 48.9% | 37.8% |
| gpt-3.5-turbo-0613 | 45 | 37.8% | 14.0% |
| gpt-4-0613 | 45 | 31.1% | 9.1% |

### Bias-corrected pass (clean) rate

observed judge pass rate 64.4%, corrected 28.2% (calibration tpr 0.79, tnr 0.41); true human clean rate 55.2%

## rt_hallucination

| | judge: hallucinated | judge: clean |
|---|---|---|
| human: hallucinated | 97 | 22 |
| human: clean | 42 | 107 |

accuracy 76.1%, precision 69.8%, recall 81.5%, specificity 71.8%, F1 0.752, Cohen's kappa 0.524

errors 2, skipped 0, items without a result 0; judge cost $4.0175, total latency 2574 s (mean 9533 ms)

### Recall by task type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Data2txt | 90 | 45 | 91.1% | 48.9% |
| QA | 90 | 36 | 75.0% | 18.5% |
| Summary | 88 | 38 | 76.3% | 20.0% |

### Recall by model

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| gpt-3.5-turbo-0613 | 45 | 17 | 52.9% | 14.3% |
| gpt-4-0613 | 44 | 13 | 53.8% | 6.5% |
| llama-2-13b-chat | 45 | 23 | 91.3% | 36.4% |
| llama-2-70b-chat | 44 | 21 | 85.7% | 39.1% |
| llama-2-7b-chat | 45 | 23 | 95.7% | 40.9% |
| mistral-7B-instruct | 45 | 22 | 90.9% | 43.5% |

### Recall by human label type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Evident Baseless Info | 71 | 71 | 83.1% | n/a |
| Evident Conflict | 48 | 48 | 91.7% | n/a |
| Subtle Baseless Info | 15 | 15 | 73.3% | n/a |
| Subtle Conflict | 7 | 7 | 71.4% | n/a |

### Which model hallucinates most (human vs judge)

| model | n | human rate | judge rate |
|---|---|---|---|
| llama-2-13b-chat | 45 | 51.1% | 64.4% |
| llama-2-7b-chat | 45 | 51.1% | 68.9% |
| llama-2-70b-chat | 45 | 48.9% | 61.4% |
| mistral-7B-instruct | 45 | 48.9% | 66.7% |
| gpt-3.5-turbo-0613 | 45 | 37.8% | 28.9% |
| gpt-4-0613 | 45 | 31.1% | 20.5% |

### Bias-corrected pass (clean) rate

observed judge pass rate 48.1%, corrected 46.3% (calibration tpr 0.73, tnr 0.74); true human clean rate 55.2%
