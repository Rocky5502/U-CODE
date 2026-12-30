# MBPP public assertion control

Frozen before extraction and scoring. This is a local design record for a
retrospective finite grammar experiment. It makes no model performance claim.

## Population and screening

Use all 974 records of Google Research's original `mbpp/mbpp.jsonl` at
`f82046ba5aabbbb427dbfd38a254d26bff08b533` (SHA-256
`ccf64ceae9c5403bf50a044cb6d505bfd2a2963ee58338ba268fd65beab92a9f`).
Also show the README evaluation subset, IDs 11 through 510 inclusive, under
the same rules. The subset overlaps the full file. Use only task IDs and
public `test_list` entries. Parse text statically. Never execute source,
setups, tests or solutions.

Accept a single top-level `assert name(args) == answer` per entry, without
a message, keywords, unpacking, attributes or extra statements. Require
one or more positional literals of type integer, string or flat list of
integers, and a literal integer or Boolean answer. Allow signed integers.
Reject Booleans as integer inputs. Ignore unsupported entries. Require one
callee per task. Merge equal argument tuples in source order. Exclude tasks
with conflicting typed labels, fewer than three distinct qualifying inputs,
or mixed signatures (ordered argument types and answer type). Keep exclusion
counts. Do not validate labels against solutions.

## One reveal and one query

Use the unchanged features and single binary operation grammar of
`scripts/literal_control.py` with all inputs and the answer type available.
Each distinct output vector on those inputs has one vote. Reveal each
input and label alone in turn, leaving at least two query positions.
Let f denote the supplied labels. Record whether the grammar contains f,
remove it if present and keep only wrong vectors matching the reveal (W).
Measure detection as disagreement with f on one queried hidden position.
Exactness and error refer only to these public cases.

For each nonempty W score a uniform wrong member of W. Compare a uniform
query with the Gini query on W, then compare Gini on W with Gini on W plus
one f vote, always scoring the same W. Uniformly average all positions
maximizing the number of disagreeing voter pairs, including all-zero ties.
Repeat for masks with at least two wrong survivors and separately for tasks
with and without f in the original grammar. Count empty masks but omit
them from rates. Insertion can supply an oracle row outside the grammar.

## Matched held-out target

For each mask with at least three wrong survivors enumerate every ordered
pair of distinct h and j in W. Withhold h throughout. Set V = W minus h
and C = V minus j. Compare original V, insertion V plus f, deletion C and
replacement C plus f on that same h and on a uniform member of C. Use the
same Gini tie distribution for both targets in each arm. Compare insertion
and replacement separately to original, and replacement directly to
insertion. Also report the uniform query baseline. Check that averaging C
over j agrees with scoring V for both arms independent of j. Check that
inserting f never hurts detection on the voting wrong set. No monotonicity
is assumed for h or for replacement relative to original.

## Accounting

Use exact rational arithmetic. Average pairs within masks, contributing
masks within problems, then problems equally within each cohort. Give
counts of problems, masks, wrong survivors and matched pairs as applicable.
Save per-problem means, paired changes and losing mask counts. For each
contrast count wins, ties and losses by sign of the problem mean change,
with positive meaning higher detection. Check count partitions and that
averaging paired changes equals differencing means. Masks and pairs share
inputs and voters within problems. Report descriptive rates only. These
public assertions are neither independent observations nor sealed tests.
