# Codeforces full-list replay

The report records the SHA-256 of the original design in `design_sha256`.
The review archive omits its date. The resulting document has the distinct
digest `anonymous_design_sha256`. The offline checker accepts only those two
specific byte sequences. The distribution manifest identifies the included copy.

The [design](DESIGN.md) was written before scoring. The five models agreed
on all 467 unique questions. Of these, 319 had fewer than three tests,
57 had unequal row lengths and three had duplicate inputs. All five panels
matched on the full test lists and order for the remaining 88 tasks (18.8%).
Only 24 tasks (5.1% of 467) had any common eligible mask. There were 42
eligible masks among 405 candidate positions.

The table gives the change in detection probability in percentage points,
averaging masks and directions within each task, then weighting tasks equally.

| Width | Full lists | Eligible tasks | Masks | Actual − removed | Inserted − removed |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 36 | 8 | 9 | +0.188 | +3.182 |
| 4 | 17 | 4 | 6 | +0.454 | +5.770 |
| 5 | 10 | 4 | 7 | 0 | +7.917 |
| 6 | 6 | 2 | 4 | 0 | +2.254 |
| 7 | 9 | 2 | 5 | 0 | +11.136 |
| 8 | 10 | 4 | 11 | 0 | +11.837 |
| All | 88 | 24 | 42 | +0.138 | +6.430 |

Detection was 88.508% with the observed votes, 88.370% after removing the
all-correct behavior and 94.801% after inserting one. In 16 of 24 tasks,
no source had that behavior to remove. Actual exceeded removed on three
tasks and tied on 21. Insertion improved 17, tied six and hurt one. These
estimates describe the selected tasks and recorded tests. The small
denominators limit comparisons across widths.

The separate post hoc directional analysis used 28–45 eligible tasks and
55–105 masks per direction. Original Gini beat uniform in all 20 directions
and leave-one-task-out position in 11. It fell below the in-sample position
oracle in all 20. Directions share tasks and models.

From the project root with Python 3.11 or later, run the following commands offline.

```sh
python3 -B -m scripts.cf_reduction --check
python3 -B -m scripts.cf_replication
python3 -B -m scripts.cf_replication --check
python3 -B -m unittest tests.test_cf_replication
```

The first command validates the five reductions and reconstructs the existing
Seed files. The next two write and compare `dist/study/cf_replication.json`.
The tests include an independent count-based Gini calculation of the primary
effects on the five panels. Every rate in the JSON is an exact fraction.
The two main differences are also given in percentage points. An empty
support has null rates. Visible indices in the task details start at zero.

The [public release](https://huggingface.co/datasets/yomi017/CosPlay/tree/0e7ad9d91c40694dd156e464f38aa7d3ace83735)
provides the CoSPlay run-0 benchmark observations. The saved `sources.json`
lists the 50 selected files. When the public metadata snapshot is available
under `dist/study/public_metadata/`, the importer checks this list against
the snapshot. The five model files contain source metadata, hashed identities,
test fingerprints, row accounting and anonymous column classes. Class zero
means agreement with the recorded reference. Other classes distinguish
outputs only within one test and panel. No submitted programs are run.

To reproduce from the public sources, run these additional commands before
the offline replay. Downloads require approximately 1.11 GB.

```sh
python3 -B -m scripts.cf_reduction --download
python3 -B -m scripts.cf_reduction --assemble
```

Rerunning the download resumes from complete reductions in the private
`dist/study/cf_reduction/` cache. Use `--model Seed --chunk 0` with
`--download` to select individual chunks. Only verified bytes enter the JSON
reader. Each complete Seed shard must reproduce the original bytes after
dropping the added identity and test metadata. The archive contains 45 LFS
objects and five Git blobs. The latter use the Git blob header and content
when checking the object ID.
