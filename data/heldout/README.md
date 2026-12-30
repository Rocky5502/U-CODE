# Audit of the CoSPlay files labeled LiveBench

The [design](DESIGN.md) records a pre-analysis expectation of a distinct data source. The complete fingerprint check contradicted that expectation in this release.

The 45 pinned files cover 3 runs and 5 models at [CoSPlay revision 0e7ad9d](https://huggingface.co/datasets/yomi017/CosPlay/tree/0e7ad9d91c40694dd156e464f38aa7d3ace83735). They yield 1,920 records, 30,720 proposal slots and 96 distinct question fingerprints. Every record matches one earlier LiveCodeBench record jointly on exact question, normalized question and tokenized full test-set fingerprints. This check includes repeated records. It does not establish that model outputs match, and it makes no claim about the original benchmarks as a whole.

In each model and run, 32 questions occur twice and 64 occur once. The disjoint exclusion counts remove 64 nonunique rows and then 64 prior matches. No data remain for a held-out score. The blank cells in the CSV mean undefined.

From the artifact root, run `python -B -m scripts.livebench` followed by `python -B -m scripts.livebench --check`. The offline replay uses only the pinned reduction. To independently regenerate the reduction, run `python -B -m scripts.livebench_import --workers 3` and then `python -B -m scripts.livebench_import --assemble`. Only the latter workflow fetches public files and needs roughly 9.2 GB of transfer. The importer verifies the pinned sources, stores partitions and metadata and never runs upstream programs.
