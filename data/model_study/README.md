# Five-model replay

The reductions come from the public [CoSPlay release](https://huggingface.co/datasets/yomi017/CosPlay/tree/0e7ad9d91c40694dd156e464f38aa7d3ace83735) accompanying [Hu et al.](https://arxiv.org/abs/2605.23491v2). We use run 0, the released programs' recorded outputs on official tests, and the release's model labels. We do not execute submissions, import prompts into a model or use the generated tests.

The release files are pinned by revision, path, byte count and SHA-256 in sources.json. The five JSON reductions preserve release order. Each row references a question fingerprint. For Seed and DeepSeek, data/benchmark_extension contains the matching partitions. To avoid duplicating these, the anchor files here add only the corresponding identity, order fingerprints and lexical flags. For Qwen, ReasonFlux and AZR, the reductions here include output equivalence classes, flags and filtering counts. A zero class is the expected answer. Other symbols preserve only within-column equality and cannot be compared across models. A missing lexical field is unknown. Test indices start at zero. digests.json covers these five reductions.

Use Python 3.11 from the artifact root. The replay needs no network access. The model sweep validates inputs and uses independent implementations to check every problem rate for Gini, uniform and the two position rules. Set workers to one to limit concurrency.

```sh
python -m scripts.model_sweep --workers 4
python -m scripts.exposure_sweep
python -m scripts.common_support
python -m scripts.source_diagnostic
python -m scripts.order_sensitivity
python -m scripts.strict_sweep
python -m scripts.sweep_tables
```

Each program writes to dist/study. Add --check to recompute and compare with existing outputs. The CSV produced by model_sweep uses percentages and percentage points. The exposure CSV stores exact fractions of one. A blank is an undefined value. The full evaluations and the prefix evaluations have separate denominators. The pairwise sweep concerns only the eight-position prefix. Panels reuse the same underlying problems.

For a source audit only, scripts.model_import streams the large original public JSON files using HTTPS ranges. That optional step needs a network connection. Use an empty cache, run the import and then run it with --assemble and the same cache. The importer requires a complete reduction, verifies the original source digests, checks the two original panels against their earlier reductions and refuses to replace different existing data.

```sh
python -m scripts.model_import --workers 3 --cache dist/recheck
python -m scripts.model_import --assemble --cache dist/recheck
```

The local records MODEL_STUDY.md, POSITION_STUDY.md and COMMON_SUPPORT.md in data/benchmark_extension document the order of analysis. The source diagnostic was added after observing all eight one-visible losses for the same voter source. The source license and applicable use conditions remain those of each dataset. The authors have not independently adjudicated the released answers.

The ReasonFlux LiveCodeBench file with index 7 matches the published SHA-256 but ends in 48,622,036 null bytes beginning at byte offset 501,219,328, inside the next input array. Only the 48 complete objects before the damaged object enter the reduction. They match the other models at zero-based problem positions 350 through 397. We omit positions 398 and 399 only from that model. No proposals or answers were imputed. The importer checks the full byte count, digest, location of the zero tail and count of complete objects before saving any of this file. The five-model inventory contains 3,748 complete records with 16 proposal slots each.
