# Five model follow-up

We chose three additional run 0 panels after completing the two initial comparisons. We inspected release filenames, sizes and one Qwen record's field types. We had not scored these three panels. The named models have all 16 required files with a release digest and include instruction tuning and reasoning variants. Use Qwen2.5-Coder-7B-Instruct, ReasonFlux-Coder-7B (CURE-7B directory) and Absolute Zero Reasoner-Coder-14B as identified by the release. We do not infer independence of training, immutable model provenance or quality rankings. Use the previous Seed-Coder and DeepSeek panels as anchors.

## Evaluation

**Counting correction, before scoring the additional panels.** The sentence below counted dataset comparisons as model directions. The design uses all ordered pairs. Five models give 20 per dataset, including two original directions and 18 new directions, for four original and 36 new comparisons across both datasets. The wording below is retained to document the correction.

Report the 16 new ordered model directions separately from the original four for each benchmark, including losses and ties. Keep all records in the count. Use the original eight-test prefix filter for comparisons, with full question, test-set and ordered prefix agreement. Apply the frozen one-visible Gini, uniform, first, last, entropy, output-class count, least confidence, held-out position prediction and same-sample optimal position controls. Prioritize the gain against the same-sample position ceiling. Keep comparisons on the same problems and masks. Report problem count, mean, negative effects and ranges over deleting one whole problem with a refitted position ceiling. None of these panels supply new independent problems. The three-visible analysis is secondary.

## Potential exposure

Record equality of a listed test input or input and answer to a released example after splitting at whitespace. For the actual prompt, flag a contiguous sequence of input tokens and a later sequence of answer tokens in the code prompt or problem text. This is a lexical screen. Short numeric strings may match by chance. Empty or unavailable prompt fields get unknown status. On a conservative comparison remove every flagged position from both panels before forming distinct behaviors and assessing error, require at least three remaining positions and use one visible test. Keep the original full-row admission rule. Recompute roles on remaining columns only, with availability fixed per task. The main order comparison continues to refer to the eight original positions. Do not interpret absence of a match as proof of novelty to a generator.

The release variables are used as evidence only. Do not execute generated code. Publish derived equality classes, boolean exposure masks, checksums and origin paths only. Data from official tests and self-generated tests must remain distinct.
