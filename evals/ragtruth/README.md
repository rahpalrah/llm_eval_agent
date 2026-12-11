# RAGTruth: hallucination detection for a retrieval-augmented assistant

Business case: a company's assistant must answer or summarise strictly from its own documents.
Before an answer reaches a customer, a judge must flag any claim the documents do not support.
This suite measures how well EvalPlane's two L3 judges (`rt_faithfulness`, `rt_hallucination`)
agree with human span-level hallucination labels, and what the judges say about which model
hallucinates most.

## Data

RAGTruth (Niu et al., "RAGTruth: A Hallucination Corpus for Developing Trustworthy
Retrieval-Augmented Language Models", ACL 2024), MIT licence.
Repo: https://github.com/ParticleMedia/RAGTruth. 17,790 responses from 6 LLMs over QA, summarisation
and data-to-text tasks. `build.py` samples 270 test-split responses (15 per task x model, about half
hallucinated where available) and 60 train-split calibration examples (disjoint sources).

## Run

```bash
# raw files (36 MB, git-ignored); build.py prints this command if they are missing
mkdir -p evals/ragtruth/raw && cd evals/ragtruth/raw
curl -sSLO https://raw.githubusercontent.com/ParticleMedia/RAGTruth/main/dataset/response.jsonl
curl -sSLO https://raw.githubusercontent.com/ParticleMedia/RAGTruth/main/dataset/source_info.jsonl
cd ../../..

python evals/ragtruth/build.py            # writes items/observations/calibration/evaluators JSON
python evals/ragtruth/run.py --api-url https://<api-host> --api-key <key> [--promote] [--skip-calibration] [--concurrency 4]
python evals/ragtruth/run.py --api-url ... --api-key ... --report-only --run-id <id>
python evals/ragtruth/test_offline.py     # metrics maths, no network
```

Outputs `report.json` and `report.md`. Raw/ must keep the licence file.
