# Finite-contract framework

Start with the [offline replay](TEST_SELECTION.md) for the five-model
comparison. The [prospective protocol](../configs/contract_protocol.json)
describes a separate experiment on release decisions.

The research prototype targets bounded integer expressions over the fixed
domain `-8..8`. It separates task admission, candidate checking, evidence
selection, reference-based evaluation, and release calibration:

The executable repository currently implements finite-domain panel construction,
query planning, replay scoring, calibration arithmetic, manifest validation and
fail-closed release abstention. Independent requirement review, sealed-oracle
custody, rights review and immutable model-revision attestation are protocol
gates. The bounded query facade accepts their results from the surrounding
workflow and does not itself establish those external facts.

1. Admit the task and seal its requirement and oracle when the study is
   confirmatory.
2. Check each candidate against the sparse obligations.
3. Freeze input-selection distributions from candidates that passed those
   obligations. The panel collapses duplicate behaviors for disagreement
   policies, while evaluation retains candidate-instance multiplicity.
4. Optionally compare the frozen choices with a paired full-domain contract.
   The full contract enters only after selection and cannot affect the query.
5. Release only after independent replay and calibration gates pass. Otherwise
   abstain with a recorded reason.

The comparison implements uniform random, distinct-behavior Gini,
instance-weighted disagreement, greedy pair coverage, fixed-smallest-input
and a guarded frontier with a one-half uniform probability floor. The guard
protects against a fixed one-point error only if the added answer is correct.
No implementation can infer an error shared by every panel member from
disagreement alone.

## Run locally

From the repository root:

```sh
export PYTHONPATH=src
python -m scripts.run_contract_benchmark --output-dir /tmp/contract-pairs
python -m scripts.run_exhaustive_query_stress --output-dir /tmp/query-stress
```

The first pair in the bundled fixture asks for twice the input plus one.
Both candidate expressions pass the three visible checks at −8, 0 and 8.
They disagree only at 1. This example freezes the test choice before it
opens the full reference.

```sh
pairs=data/formal_verification/contract_pairs
mkdir -p dist/example
sed -n '2p' "$pairs/tasks.jsonl" > dist/example/sparse.json
sed -n '1p' "$pairs/tasks.jsonl" > dist/example/exact.json
python -m scripts.verify_candidate \
  --task dist/example/sparse.json \
  --candidates "$pairs/example_candidates.json" \
  --audit-task dist/example/exact.json
```

The report should give `proved_candidates = 2` and `wrong = 1`. The
expected number of detections is 1/14 for uniform sampling, 1 for maximum
Gini disagreement and 15/28 for the half-uniform mixture. The sparse
proof covers only the three visible points. Omit `--audit-task` to inspect
the choices before scoring them.

Outputs are JSON. Query laws give exact rational masses. The optional audit
counts full-domain mismatches and expected mismatches detected by each frozen
query law. This is an offline engineering tool over constructed references,
not evidence of correctness on natural-language requirements or real code.

The separate `ucode.verification_framework` module offers immutable evidence
plans and explicit abstention reasons for callers that already have candidate
panels. Its release helper accepts proof, replay and calibration gate results
from the surrounding workflow. Those booleans must be backed by the existing
verifier, replay and calibration procedures before a release decision is used.

## Composed controls

`src/ucode/composed_contracts.py` adds 24 authored function/parameter targets
as 48 paired sparse and exact task records. The opt-in API runner compares a
fully stated requirement against a three-example prompt across five configured
routes in the local workspace. Its preview is offline:

```sh
python scripts/run_composed_control.py --output /tmp/composed-control.json
python scripts/run_external_control.py --output /tmp/public-control.json
```

The main benchmark, composed control, independent DSL translation and query
stress suites have separate data and estimands. Their counts must not be pooled
as though they were independent tasks.

For an already collected composed prompt panel, the offline analyzer checks
the fixed 240-slot plan and reports aggregate counts by prompt condition and
route, paired parseability, paired outcome transitions, and available usage
telemetry. It never prints provider response text or service error details.
Keep receipts in the ignored `runs/` directory.

```sh
PYTHONPATH=.:src python scripts/analyze_composed_panel.py \
  --receipts runs/composed-paired-v1
```

Use `--partial` only while some receipt slots are missing or still in flight.
This report remains a first-party finite-domain diagnostic.

To replay the six frozen one-query policies against a complete recorded panel,
run

```sh
PYTHONPATH=.:src python scripts/replay_composed_queries.py \
  --receipts runs/composed-paired-v1 \
  --output /tmp/composed-query-replay.json
```

The replay freezes selection from sparse-passing candidates before attaching
the paired exact reference. It reports exact finite-query expectations and
keeps response-instance and within-task behavior-class denominators separate.
It makes no provider requests and does not establish natural-program
correctness or a causal prompt effect.
