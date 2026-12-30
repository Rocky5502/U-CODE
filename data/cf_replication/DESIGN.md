# Codeforces full-list replication design

Written on 2026-12-29 before scoring the extension. This is an additional public
dataset analysis. Seed has an existing single-panel reduction. This design is
local and the five-model comparison is exploratory.

## Cohort and checks

Use all ten CodeForces chunks per model from public yomi017/CosPlay revision
`0e7ad9d91c40694dd156e464f38aa7d3ace83735`, main run 0. Fix the model list to
`scripts.model_import.MODELS` (Seed, DeepSeek, Qwen, ReasonFlux, AZR). Use the
public metadata inventory, HTTPS, exact byte lengths, SHA-256 for LFS objects
and the Git blob ID for other objects. Save only verified reductions. Require
the reconstructed Seed shards to match the ten previously pinned reductions
byte for byte, including exclusions, attempted rows, rejected rows and order.

Use `scripts.import_benchmarks.project` on every record. Retain only full
matrices for scoring and discard any derived prefix. Preserve the count and
reason for all exclusions. One position is one recorded test. A full matrix
covers every recorded position for all 16 attempts. Count only the reducer's
accepted rows. Report empty panels too. For each model count exact question
hashes across all records before dropping exclusions and duplicates. Match
unique exact questions, normalized full test multisets and exact ordered
input and output lists across the five panels. Hash every position even when
there are more than eight. Report model coverage, each stage of joint
alignment, widths, and losses to eligibility. Never select a width by outcome.

## Primary comparison

For each aligned task consider each single visible position. Collapse duplicate
behaviors after filtering for a correct answer there. Require at least one
surviving behavior with a mistake elsewhere in **every** panel. Hold those
masks and the target's distinct wrong survivors fixed across all arms.

Use `scripts.common_support.analyze` independently at each complete width.
For every ordered pair of distinct models, select a remaining test by maximum
source disagreement, averaging tied actions uniformly. Actual uses the
observed survivors. Removed deletes the all-correct behavior if present.
Inserted adds exactly one all-correct behavior to the removed set. Score the
fraction of target wrong survivors detected by the query. Report actual
minus removed and inserted minus removed, including positive, tied and
negative task counts. Uniform, leave-one-task-out position and in-sample
position oracle scores give context. Fit positions within width and target.

Average equally over the other four sources, five targets and eligible masks
within each task, then equally over eligible tasks across all widths. Use
exact fractions. Report task and mask denominators, including widths with no
eligible masks. Empty support gives undefined rates. Interpret differences
as conditional on these recorded behaviors and lists. Shared tasks and
models preclude treating directions or masks as independent replicates.

## Separate post hoc diagnostic

For each of the 20 directions use `scripts.position_study.analysis` at each
width on pairwise aligned complete lists, with one visible test. It requires
a surviving source voter and a wrong target survivor. Report masks, tasks,
original Gini, uniform, learned position and position oracle by width and
task-weighted across widths. The direction-specific support can differ from
the primary support. Keep these estimates separate from the primary effects.
