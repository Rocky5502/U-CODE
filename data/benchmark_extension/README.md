# CodeContests and LiveCodeBench replay

The reduced tables come from [CoSPlay by Hu et al.](https://arxiv.org/abs/2605.23491), [release 0e7ad9d](https://huggingface.co/datasets/yomi017/CosPlay/tree/0e7ad9d91c40694dd156e464f38aa7d3ace83735). The release card identifies MIT terms. Original contest materials and generated source are excluded. Cite [Li et al., Science, 2022](https://doi.org/10.1126/science.abq1158) for CodeContests and [Jain et al., ICLR, 2025](https://openreview.net/forum?id=chfJJYC3iL) for LiveCodeBench.

The original arm uses Seed-Coder-8B-Instruct run 0. A second arm uses DeepSeek-Coder-V2-Lite-Instruct run 0 under deepseek/. Both use released benchmark outputs. The authors' separate generated tests are outside this analysis. Each task has a text fingerprint. Integers in a program row identify equality classes local to a column. Zero denotes agreement with that test's recorded reference. Test-level equivalence compares whitespace-delimited tokens. Nonzero integers preserve equality among wrong outputs without identifying the literal answers. Do not compare these integers across columns or models.

## Two distinct sets of records

The original design requires full alignment between listed inputs, answers, execution rows and Boolean correctness flags. See DESIGN.md for the sequence of decisions. We added a separate eight-test analysis after inspecting shapes. Its records have more than eight published inputs, complete reference arrays, and exactly eight positions in each execution and flag row. The public [configuration](https://github.com/sanae-ai/CoSPlay/blob/11e3b1e244b0dd910af169a7d0b4743a8c26498d/evaluation/evaluation_config.py#L19) sets a default of eight tests. The [evaluator](https://github.com/sanae-ai/CoSPlay/blob/11e3b1e244b0dd910af169a7d0b4743a8c26498d/evaluation/execution.py#L345) iterates over an initial segment and stores results by position. We assume its ordering applies to these release files. We check the flags against the first eight answers before accepting each program. This does not show which additional tests the program would pass, or prove equivalence to contest judging.

The top-level record preserves the strict exclusion reason. A nested prefix record, if present, carries the reduced eight-test data. We never combine the two populations in an estimate. Records lacking a usable schema, having repeat inputs, or an insufficient number of test cases are excluded before eligibility checks. We drop a program on any missing, recognized error, or inconsistent output. We deduplicate complete behaviors within tasks and use only surviving wrong vectors for paired comparisons. Failure rates condition which programs can contribute.

## Reproduction

From the root of the project or the anonymous archive use Python 3.11 and run the following commands. Matplotlib is needed only for plotting.

```sh
export PYTHONPATH=src
python -m scripts.benchmark_extension
python -m scripts.check_extension_pairs
python -m scripts.report_benchmarks
python -m scripts.benchmark_extension --model DeepSeek
python -m scripts.check_extension_pairs --data-dir data/benchmark_extension/deepseek --report dist/study/benchmark_deepseek.json
python -m scripts.report_benchmarks --report dist/study/benchmark_deepseek.json
python -m scripts.matched_benchmarks
python -m scripts.transfer_benchmarks
python -m scripts.check_benchmark_transfer
python -m scripts.benchmark_controls
python -m scripts.benchmark_tables
python -m scripts.report_benchmarks --secondary dist/study/benchmark_deepseek.json --figure figures/benchmark_extension
```

The matched comparison uses only eight-test records with unique identical question digests and matching full test-set fingerprints in both models. It computes each model's effects on the intersection of eligible tasks separately for insertion and replacement. A shared task can have different qualifying masks, voting programs and error patterns. No model rankings follow from these comparisons.

The transfer comparison also checks the exact order of the first eight listed input and answer strings, using test_order.json. Each entry binds to a verified source and its reduced file. A null entry falls outside the eight-test arm. Equality establishes the listed order only. Execution of these positions remains an assumption. One model supplies every vote and the other supplies every target. We replace a wrong source voter, then evaluate the change on the remaining source behaviors and all eligible wrong target behaviors under the same choice of test. In the disjoint comparison, we remove targets whose failure positions duplicate a source behavior's. The same_masks comparison scores all targets on the masks that have at least one remaining target. The directions can have different eligible problems.

The optional source audit uses the network. Run `python -m scripts.benchmark_order --workers 3` to check the publisher's files against the reduced files in retryable byte ranges and collect order fingerprints, then `python -m scripts.benchmark_order --assemble` to compare the resulting bytes with the archived table. The order audit also supports initial reduction of missing files. It never runs any generated code.

The controls report restricts insertion to multiple wrong survivors and breaks replacement down by voting width. It also compares natural voting with uniform choice for each transfer direction. The nonempty scope requires a source with at least one original distinct vote after the visible test, and at least one wrong target survivor. It uses the same source and target roles as the other scopes. A correct source behavior may occur naturally. Only the visible answer enters source eligibility and natural query choice. The nonempty analysis evaluates performance conditional on a wrong target. Failed rows and unmatched tasks remain outside the comparison.

The JSON report in dist/study contains exact fractions and task-level results. The CSV reports percentages and percentage-point changes. Blank cells indicate unavailable estimates or inapplicable comparisons. The population named primary uses all qualifying observations within its input frame. The all_16 subset requires every program to have a complete usable row before testing. The nonoverlap subset removes any matched fingerprint. The overlap check uses exact questions against Codeforces, and exact questions, normalized question text and sorted tokenized input/output pairs across the two new sources. Distinct text can describe identical tasks. No claim of independence follows from a failed match.

For each task we average equally over every qualifying visible-test subset, then give each contributing task equal weight. Neither masks nor ordered swaps count as independent tasks. The oracle ceiling uses all labels for evaluation only. The insertion arm adds one exact behavior after removing any existing exact behavior. In the fixed-width comparison a wrong behavior stays out of the vote while another is replaced. Each selected query is evaluated both on the remaining voters and on the reserved behavior. The leave-one-task-out ranges are descriptive, with no population coverage guarantee.

The optional importer `python -m scripts.import_benchmarks --output /tmp/contest-reduction` reads the 16 public files for Seed-Coder over HTTPS, validates them against sources.json and compares derived bytes to digests.json. Run `python -m scripts.import_benchmarks --model DeepSeek --output /tmp/deepseek-reduction` for the other 16 files. Neither command executes a candidate. Use clean output directories for fresh reductions. The full source transfer is approximately 4.3 GB per model. Offline replay uses only the compact tables in this directory.
