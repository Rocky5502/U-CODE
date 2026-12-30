# One reveal on public MBPP assertions

Adding one exact vote raised detection of voting members by 5.085491
percentage points and lowered detection of held-out vectors by 5.818691
points on the same 269 problems. Votes are distinct output vectors from
a finite expression grammar. The experiment measures disagreement with
public labels. It provides no estimate of language model performance.

[DESIGN.md](DESIGN.md) records the rules fixed before scoring. Of 974
problems, 548 had fewer than three distinct qualifying inputs and two
had mixed signatures. Each of the remaining 424 has three cases. One
case is revealed at a time, leaving a choice between two queries. Of
1,272 masks, 341 had no wrong survivors, 123 had one and 174 had two.
The 500 problems in the upstream evaluation split overlap the full file.
Of these, 226 qualified and 193 of their 678 masks were empty.

| Wrong survivors | Problems | Masks | Uniform | Gini without exact | Gini with exact |
|---|---:|---:|---:|---:|---:|
| Full, at least one | 360 | 931 | 83.882040% | 84.706451% | 89.746974% |
| Full, at least two | 324 | 808 | 84.208199% | 85.131554% | 88.496624% |
| Evaluation, at least one | 189 | 485 | 83.889822% | 84.864711% | 90.297435% |
| Evaluation, at least two | 172 | 419 | 84.478624% | 85.513298% | 89.169508% |

Across the 360 problems, Gini without the exact vote beat uniform on
112, tied on 177 and lost on 71. Adding the exact vote improved detection
on 121 and tied on 239. Both comparisons score a uniform wrong survivor.
The report's ceiling uses the best position given the hidden labels.

For the matched comparison, hold out one wrong vector h. Original voters
are all other wrong survivors V. Insertion adds the exact vector to V.
Replacement removes one j from V and adds the exact vector. The common
members are V excluding j. Both targets use identical query distributions
within each arm. The full comparison uses 634 masks on 269 problems and
151,356 ordered pairs. Evaluation uses 328 masks on 143 problems and
73,142 pairs.

| Target | Uniform | Original | Insertion | Replacement |
|---|---:|---:|---:|---:|
| Full, common member | 85.463039% | 85.146495% | 90.231986% | 96.755348% |
| Full, held out | 85.463039% | 94.555351% | 88.736660% | 85.526548% |
| Evaluation, common member | 85.645033% | 85.858244% | 90.968489% | 96.918795% |
| Evaluation, held out | 85.645033% | 94.244200% | 89.053114% | 86.129544% |

| Held-out change | Points | Wins | Ties | Losses |
|---|---:|---:|---:|---:|
| Full, insertion minus original | −5.818691 | 29 | 169 | 71 |
| Full, replacement minus original | −9.028803 | 39 | 125 | 105 |
| Full, replacement minus insertion | −3.210112 | 29 | 128 | 112 |
| Evaluation, insertion minus original | −5.191086 | 18 | 87 | 38 |
| Evaluation, replacement minus original | −8.114656 | 23 | 63 | 57 |
| Evaluation, replacement minus insertion | −2.923570 | 17 | 64 | 62 |

The grammar contained an exact vector on 154 of 424 problems. On the
117 such problems in the matched cohort, insertion changed held-out
detection by −13.512445 points. On the other 152 matched problems, it
changed detection by +0.103475 points. In the latter group insertion
supplies an oracle vote outside the grammar. The groups differ in their
problems and survivor counts. This breakdown is descriptive.

Rates are rounded here. The report stores exact fractions. Each ordered
pair has equal weight within a mask, each eligible mask within a problem,
and each contributing problem within a cohort. Sign counts use problem
means. The `tasks` array gives per-problem rates, changes, losing mask
counts and survivor counts in reveal order. An absent cohort means zero
eligible masks for that problem. `groups` includes both populations,
each with `with_exact` and `without_exact` breakdowns. A held-out vector
comes from the same problem and grammar as the voters. Masks overlap,
and exactness covers only the supplied cases.

Run these offline commands from the project or extracted archive root
using Python 3.11 and its standard library.

```sh
python3 -B -m scripts.mbpp_control --check
python3 -B -m scripts.mbpp_control
python3 -B -m unittest discover -s tests -p test_mbpp_control.py
```

The first command verifies the design, license, cases and replay digest
and compares existing report bytes. In archives without the generated
report, the second command writes `dist/study/mbpp_control.json`.
From `scripts/`, use `python3 -B mbpp_control.py --check`. The only sibling
module needed for scoring is `literal_control.py`. To verify extraction,
add `--build-from /path/to/mbpp.jsonl` to the first command. Use the same
option without `--check` to rebuild the derived cases and report. A dash
reads the original bytes from standard input.

Derived from Google Research's Mostly Basic Python Problems, released with
Austin et al., [Program Synthesis with Large Language Models](https://arxiv.org/abs/2108.07732)
(2021). The original contains 974 records. The upstream evaluation split
uses IDs 11–510. The full file also includes training and prompting records.
Changes consist of filtering public assertions, extracting typed literal
pairs, merging duplicates, retaining IDs and computing aggregate counts.
No solutions, test code or prompts are redistributed here. The upstream
repository's Apache License 2.0 is reproduced in [LICENSE](LICENSE).
The [MBPP dataset card](https://huggingface.co/datasets/google-research-datasets/mbpp)
identifies the data as [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
Keep the dataset credit and description of these changes with the derived cases.

| Pinned source | SHA-256 |
|---|---|
| [Original JSONL](https://github.com/google-research/google-research/blob/f82046ba5aabbbb427dbfd38a254d26bff08b533/mbpp/mbpp.jsonl) | `ccf64ceae9c5403bf50a044cb6d505bfd2a2963ee58338ba268fd65beab92a9f` |
| [Dataset README](https://github.com/google-research/google-research/blob/f82046ba5aabbbb427dbfd38a254d26bff08b533/mbpp/README.md) | `a648ec210c94b614b63e0065c5af3f2e8fe144a8d7dbe3a2149baead9d87ff92` |
| [Repository license](https://github.com/google-research/google-research/blob/f82046ba5aabbbb427dbfd38a254d26bff08b533/LICENSE) | `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30` |

The pinned commit resolves to root tree
`b3669cebc61a25796cd184167a4a967595a49b34` and MBPP tree
`091a54b487df0cb0cf4d5e5ab8ad0bf5a38d0ee8`. The script pins SHA-256
digests for the design, license and derived cases. The report digest is
in [report.sha256](report.sha256).
