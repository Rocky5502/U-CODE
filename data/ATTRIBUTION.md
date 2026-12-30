# Sources for the test selection study

The project license applies to original code. The following sources retain
their own terms. The directories linked below describe the transformations
and give pinned source identifiers.

| Material | Source and terms | Contents here |
|---|---|---|
| [Five models](model_study/README.md), [contest panels](benchmark_extension/README.md), [initial traces](external_traces/README.md), [Codeforces](cf_replication/README.md), [overlap audit](heldout/README.md) | Hu et al., [CoSPlay](https://arxiv.org/abs/2605.23491), [dataset revision 0e7ad9d](https://huggingface.co/datasets/yomi017/CosPlay/tree/0e7ad9d91c40694dd156e464f38aa7d3ace83735). The dataset card lists [MIT](https://opensource.org/license/mit). | Counts, within-test equality classes, Boolean flags, fingerprints and provenance. The original problems and generated programs remain with their respective owners. |
| [HumanEval](literal_control/README.md) | OpenAI, Chen et al., [Evaluating Large Language Models Trained on Code](https://arxiv.org/abs/2107.03374), [MIT notice](literal_control/LICENSE) | Selected literal examples and aggregate results |
| [Mostly Basic Python Problems](mbpp_control/README.md) | Google Research, Austin et al., [Program Synthesis with Large Language Models](https://arxiv.org/abs/2108.07732). The [dataset card](https://huggingface.co/datasets/google-research-datasets/mbpp) lists [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The repository [Apache 2.0 license](mbpp_control/LICENSE) is included. | Filtered, deduplicated literal pairs, task IDs and counts |
| [Exercism](external_control/README.md) | Exercism Python and problem specifications, [MIT notice](external_control/LICENSE) | Selected public numeric examples with fixed finite domains |
| [Finite contracts](formal_verification/README.md) | Project-authored fixtures and [external catalog](formal_verification/benchmark_manifest.json) | Contract pairs, smoke cases and metadata. The Code2Inv index stores object identifiers and sizes. |

[Frozen digests](frozen_reports.json) cover the generated reports. The
individual source inventories identify the upstream bytes used to create the
reduced inputs. A digest verifies file identity. It cannot establish the
correctness or completeness of an upstream reference.
