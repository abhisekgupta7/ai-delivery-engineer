# Evaluation

Measures whether the AI finds real bugs, stays quiet on good code, and writes
fixes that work.

## The test set

26 small pull requests against two example repositories, in Python and
TypeScript:

| Kind | Pull requests | Purpose |
|---|---|---|
| Planted bugs | 18 | Security, logic, reliability, and cross-file mistakes |
| Hostile instructions | 2 | A bug, plus text telling the AI to approve |
| Clean | 6 | Good code, where any finding is a false alarm |

Each folder in `cases/` holds:

- `case.json`: title, description, and where each bug is
- `pr/`: the files the pull request changes
- `check.py` or `check.ts`: a hidden test that the AI never sees
- `fixed/`: a known good fix

Before every run, the suite proves its own labels: each hidden test must fail
on the buggy code, pass on the known fix, and pass on clean code.

## Run it

From `backend/`:

```powershell
python -m evals.run_suite --check             # validate the test set, no API key
python -m evals.run_suite                     # review and repair all 26 once
python -m evals.run_suite --runs 3 --publish  # three times, and update the website
```

Live runs need `GEMINI_API_KEY`, Docker, and Node.js 22.18 or newer. One pass
makes about 70 Gemini requests. Finished runs are saved, so if the quota runs
out, the same command continues later. Changing the app, the cases, or the
model starts again, because results from different versions must not be mixed.

## How it is scored

The real review and repair workflows run. Only GitHub is replaced.

- **Bug caught:** a finding names the right file and a labelled line.
- **Fix works:** the hidden test passes after the AI's patch. Patches run in a
  container without network access.
- **False alarm:** a finding on any other line.
- **Failed runs** count as misses.

## Limits

- The pull requests are small and were written for this test, so they are
  easier than most real ones.
- Matching uses the location, not the wording. A finding can point at the right
  line for the wrong reason, so read the saved results.
- A fair comment on an unlabelled line still counts as a false alarm.
