# RAGTruth hallucination detection report

Run `7bb11dbb-93f0-4e61-832a-409364375293`; 270 test items; human hallucination rate 44.8%. Positive class = hallucinated (judge `fail`).

## rt_faithfulness

| | judge: hallucinated | judge: clean |
|---|---|---|
| human: hallucinated | 67 | 49 |
| human: clean | 32 | 116 |

accuracy 69.3%, precision 67.7%, recall 57.8%, specificity 78.4%, F1 0.623, Cohen's kappa 0.367

errors 6, skipped 0, items without a result 0; judge cost $0.0000, total latency 1540 s (mean 5705 ms)

### Recall by task type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Data2txt | 88 | 44 | 40.9% | 22.7% |
| QA | 89 | 35 | 85.7% | 27.8% |
| Summary | 87 | 37 | 51.4% | 14.0% |

### Recall by model

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| gpt-3.5-turbo-0613 | 44 | 17 | 23.5% | 14.8% |
| gpt-4-0613 | 44 | 13 | 7.7% | 6.5% |
| llama-2-13b-chat | 42 | 20 | 70.0% | 22.7% |
| llama-2-70b-chat | 44 | 21 | 71.4% | 43.5% |
| llama-2-7b-chat | 45 | 23 | 82.6% | 27.3% |
| mistral-7B-instruct | 45 | 22 | 63.6% | 21.7% |

### Recall by human label type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Evident Baseless Info | 70 | 70 | 58.6% | n/a |
| Evident Conflict | 45 | 45 | 57.8% | n/a |
| Subtle Baseless Info | 14 | 14 | 78.6% | n/a |
| Subtle Conflict | 8 | 8 | 50.0% | n/a |

### Which model hallucinates most (human vs judge)

| model | n | human rate | judge rate |
|---|---|---|---|
| llama-2-13b-chat | 45 | 51.1% | 45.2% |
| llama-2-7b-chat | 45 | 51.1% | 55.6% |
| llama-2-70b-chat | 45 | 48.9% | 56.8% |
| mistral-7B-instruct | 45 | 48.9% | 42.2% |
| gpt-3.5-turbo-0613 | 45 | 37.8% | 18.2% |
| gpt-4-0613 | 45 | 31.1% | 6.8% |

### Bias-corrected pass (clean) rate

observed judge pass rate 62.5%, corrected 39.1% (calibration tpr 0.79, tnr 0.48); true human clean rate 55.2%

## rt_hallucination

| | judge: hallucinated | judge: clean |
|---|---|---|
| human: hallucinated | 98 | 21 |
| human: clean | 42 | 107 |

accuracy 76.5%, precision 70.0%, recall 82.4%, specificity 71.8%, F1 0.757, Cohen's kappa 0.532

errors 2, skipped 0, items without a result 0; judge cost $0.0000, total latency 845 s (mean 3131 ms)

### Recall by task type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Data2txt | 90 | 45 | 91.1% | 40.0% |
| QA | 90 | 36 | 77.8% | 18.5% |
| Summary | 88 | 38 | 76.3% | 28.0% |

### Recall by model

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| gpt-3.5-turbo-0613 | 45 | 17 | 52.9% | 17.9% |
| gpt-4-0613 | 44 | 13 | 61.5% | 9.7% |
| llama-2-13b-chat | 45 | 23 | 91.3% | 40.9% |
| llama-2-70b-chat | 44 | 21 | 85.7% | 30.4% |
| llama-2-7b-chat | 45 | 23 | 95.7% | 36.4% |
| mistral-7B-instruct | 45 | 22 | 90.9% | 43.5% |

### Recall by human label type

| group | n | hallucinated | recall | false-positive rate |
|---|---|---|---|---|
| Evident Baseless Info | 71 | 71 | 84.5% | n/a |
| Evident Conflict | 48 | 48 | 89.6% | n/a |
| Subtle Baseless Info | 15 | 15 | 80.0% | n/a |
| Subtle Conflict | 7 | 7 | 71.4% | n/a |

### Which model hallucinates most (human vs judge)

| model | n | human rate | judge rate |
|---|---|---|---|
| llama-2-13b-chat | 45 | 51.1% | 66.7% |
| llama-2-7b-chat | 45 | 51.1% | 66.7% |
| llama-2-70b-chat | 45 | 48.9% | 56.8% |
| mistral-7B-instruct | 45 | 48.9% | 66.7% |
| gpt-3.5-turbo-0613 | 45 | 37.8% | 31.1% |
| gpt-4-0613 | 45 | 31.1% | 25.0% |

### Bias-corrected pass (clean) rate

observed judge pass rate 47.8%, corrected 51.5% (calibration tpr 0.70, tnr 0.76); true human clean rate 55.2%
