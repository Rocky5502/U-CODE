# Study of test order and transfer

This follow-up uses the prior retrospective analyses. It was specified after seeing natural transfer against uniform sampling and before calculating its position controls. It is a local design record, with no external preregistration. Run 0, the eight-test eligibility rules, survival on one visible input, tie handling, deduplication, and averaging remain as in the original nonempty comparison. Use all existing CodeContests and LiveCodeBench problems, both directions, without additional tuning.

## Main question

How much of the observed benefit of disagreement can the ordering of the published tests explain? The primary comparison is the mean of Gini minus an upper bound for every position-only policy. Use one rule per benchmark and direction. Allow a separate action distribution for each visible index, with no use of the current problem, outputs or description. Maximize average detection on these same evaluation problems with the original within-problem weights. This is a deliberately optimistic oracle for test position. Report all four comparisons even when the oracle exceeds disagreement.

## Other rules and controls

Also compare with querying the first available input, the last available input, uniform choice, entropy, least confidence, number of output classes and a position rule fit without the evaluated problem. Fit an independent policy for each visible position using the same weighting. If no training problem contributes a particular visible position, choose uniformly. Use uniform ties. For a target-aware ceiling, choose an optimal input for each mask using its true target error rates. Keep all policy arms on the same eligible masks, charge exactly one query, and use no target feedback to select an input in a natural vote policy.

Repeat under three visible inputs. Preserve all remaining unseen columns. Treat this and all additional controls as exploratory. Report counts, exact rates, paired differences, direction of effects, leave-one-problem-out ranges and worst-case sensitivity to ties. Never treat within-problem masks or outputs as independent samples.

For a wider check, compare distinct-vote Gini against uniform on every mask with a wrong target, using a fallback when votes are empty. Check that removing reference labels from hidden source columns preserves the result. Repeat with duplicate source votes retained. Assess a new model panel, if available, separately and identify its selection procedure before collecting measures.
