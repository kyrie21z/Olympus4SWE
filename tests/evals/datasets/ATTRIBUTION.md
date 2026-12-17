# External Benchmark Dataset Attribution

- **`clarifycodebench_30.jsonl`**:
  - Source: [ClarifyCodeBench](https://github.com/fangz-cs/ClarifyCodeBench) (`data/ClarifyCodeBench.jsonl`), *arXiv:2607.00711* (`MIT License`).
  - Selection: Stratified sample of 30 tasks across `K in {1, 2, 3}` key questions and ambiguity taxonomies (`seed=42`) generated via `python -m tests.evals.benchmarks.import_dataset --benchmark clarifycodebench --fetch --limit 30 --seed 42`.
  - Metrics ported under MIT License: `TKQR` (Turn-discounted Key Question Rate) and `ORA` (Optimal Round Adherence) in `tests/evals/benchmarks/clarifycodebench.py`.

- **Ambig-SWE Importer (`tests/evals/benchmarks/ambig_swe.py`)**:
  - Target upstream dataset: [InteractiveSWEAgents / Ambig-SWE](https://github.com/sani903/InteractiveSWEAgents) (`arXiv:2502.13069`, `underspecified.csv` + `fully-specified.csv`).
  - Usage: Run `python -m tests.evals.benchmarks.import_dataset --benchmark ambig-swe --fetch --limit 20 --output tests/evals/datasets/ambig_swe_20.jsonl` whenever generating repo-level SWE clarification fixtures locally.

- **`recall-eval` Adapter (`tests/evals/nyx_recall_eval.py`)**:
  - Target upstream dataset: [huggingface/recall-eval](https://huggingface.co/datasets/huggingface/recall-eval) (`Apache-2.0 License`; real Claude Code / Codex / Pi / OpenCode coding-agent sessions & bilingual EN/ZH ShareGPT traces).
  - Usage: Download splits locally (not committed to git) and run `uv run --with pyarrow python -m tests.evals.nyx_recall_eval --dataset-dir <dir> --sets sharegpt-en sharegpt-zh funes-memory`.

- **`featurebench_tier2_v1.json` (Tier 2 Frozen FeatureBench Slice — 12 Tasks)**:
  - Source: [LiberCoders/FeatureBench](https://huggingface.co/datasets/LiberCoders/FeatureBench) (`split="lite"`, `MIT License`; [GitHub](https://github.com/LiberCoders/FeatureBench)).
  - Selection: 12 real Level-1 tasks — 1 representative task per distinct CPU-runnable open-source Python repository in `lite` (excluding GPU-only `linkedin/Liger-Kernel`), stratified across `compact` (1–2 masked files), `medium` (5–8 files), and `hard` (11–21 files) difficulty tiers.
  - Usage: Materialize via `uv run python -m tests.evals.benchmarks.featurebench_harbor --tier2-slice --fetch --output <dir>` or run/dry-run the Tier 2 baseline comparison (`pure_pi` vs `olympus`) via `uv run python -m tests.evals.benchmarks.tier2_eval --suite featurebench --dry-run`.

- **`swe_evo_tier2_v1.json` (Tier 2 Frozen SWE-EVO Slice — 10 Tasks)**:
  - Source: [Fsoft-AIC/SWE-EVO](https://huggingface.co/datasets/Fsoft-AIC/SWE-EVO) (`split="test"`, *arXiv:2512.18470*, `MIT License`; [FSoft-AI4Code/SWE-EVO](https://github.com/FSoft-AI4Code/SWE-EVO)).
  - Selection: 10 real long-horizon release-to-release software evolution tasks spanning all 7 upstream Python repositories (`psf/requests`, `modin-project/modin`, `iterative/dvc`, `scikit-learn/scikit-learn`, `pydantic/pydantic`, `dask/dask`, `conan-io/conan`) and all 4 upstream pytest log parsers (`parse_log_pytest`, `parse_log_pytest_options`, `parse_log_pytest_v2`, `parse_log_pytest_pydantic`), averaging 18.3 changed files and 793.8 tests per task.
  - Metrics ported under MIT License: official SWE-EVO `Fix Rate` (`f2p_passed / f2p_total` iff `p2p_failed == 0`, else `0.0`), `Resolved Rate`, `F2P Pass Rate`, and `P2P` full-regression pass rate in `tests/evals/benchmarks/swe_evo_harbor.py`.
  - Usage: Materialize via `uv run python -m tests.evals.benchmarks.swe_evo_harbor --tier2-slice --fetch --output <dir>` or run/dry-run the Tier 2 baseline comparison (`pure_pi` vs `olympus`) via `uv run python -m tests.evals.benchmarks.tier2_eval --suite swe_evo --dry-run`.
