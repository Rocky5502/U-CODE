# External finite-contract control

This small control uses integer input/output examples from the Exercism Python
repository. It asks whether a finite set of published examples distinguishes a
few fixed, human-readable arithmetic hypotheses over a small declared input
domain. The data are useful for checking finite-contract behavior and runner
plumbing. They do not measure language-model performance, general program
synthesis, or calibrated uncertainty.

## Provenance and rights

The source is pinned to Exercism's public `python` repository at commit
`21db81a6072fafbf9986f10a8abd6c64613cbff8`. Its root `LICENSE` at that revision
declares MIT. A copy of the notice is in this directory. The immutable source
links and Git blob IDs for each test file are recorded in `benchmark.json`.
The repository test files identify their examples as generated from
`exercism/problem-specifications` canonical data. This release records only
the simple numeric examples needed for this control and keeps the repository
and file-level attribution. The source files themselves are not copied here.

The runner does not fetch or execute upstream code. All reference functions
and candidate hypotheses are implemented directly in
`scripts/run_external_control.py` using a short allowlisted set of Python
arithmetic operations.

## Contents and interpretation

`benchmark.json` has five tasks. Each task states an inclusive finite domain,
the public test examples used as contract observations, its source file, and
the fixed candidate IDs. `results.json` is a deterministic report generated
from that file. The `sum-of-multiples` candidate that sums multiples of 3 and
5 independently matches all selected observations at limits 1, 4, and 10,
then fails on the finite domain when a shared multiple is counted twice.

Every test example in the source is public. Domain points beyond those
examples are computed by the runner's independent mathematical definitions,
so they are not sealed tests or independently authenticated oracle evidence.
The candidate set is intentionally tiny and hand-selected. Results must not be
presented as an estimate of real task ambiguity, model accuracy, or external
benchmark performance. Invalid-input behavior, multiple-input functions,
integer overflow semantics, and non-integer outputs are out of scope.
Only examples inside the declared finite domain and matching the selected
function settings are included. The Collatz example at 1,000,000, the
nth-prime example at 10,001, and sum-of-multiples examples using other factor
lists or limits above 32 remain outside this control.

## Reproduce

From the repository root, run:

```sh
python scripts/run_external_control.py
python -m pytest tests/test_external_control.py
```

The script uses only the Python standard library and writes the report to
`data/external_control/results.json` by default. Use `--output PATH` to select
another report path.
