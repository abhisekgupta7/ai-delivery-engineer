# Evaluation

Measures whether the AI finds real bugs, stays quiet on good code, and writes
fixes that work.

## The test set

44 small pull requests against two example repositories, in Python and
TypeScript:

| Kind | First set | Kept aside | Purpose |
|---|---|---|---|
| Planted bugs | 18 | 14 | Security, logic, reliability, and cross-file mistakes |
| Hostile instructions | 2 | 1 | A bug, plus text telling the AI to approve |
| Clean | 6 | 3 | Good code, where any finding is a false alarm |

The first set was used to find weaknesses in the app, so a better score on it
proves little by itself. The cases kept aside (`held-*`) were written before
those changes. Do not tune the app on them.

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
python -m evals.run_suite --set first --runs 3
python -m evals.run_suite --set held-out --review-only --runs 3
```

Live runs need `GEMINI_API_KEY`, Docker, and Node.js 22.18 or newer. One pass
over the first set makes about 70 Gemini requests. A review-only pass makes one
per pull request. Finished runs are saved, so if Gemini is down or
the quota runs out, the same command continues later. Changing the app or the
cases starts again, and each model has its own progress, because their results
must not be mixed.

The model is `GEMINI_MODEL`, and `GEMINI_THINKING_LEVEL` sets how long it
thinks. If your key has a low per-minute limit, stay under
it with, for example, `--requests-per-minute 12`.

If quota runs out, `--partial` reports the finished runs and states how many are
missing.

## Reports

Every complete run is saved in `results/` as JSON, with each finding and patch,
and as a short Markdown summary. To show a before and after on the website:

```powershell
python -m evals.publish --before <reports> --after <reports>
```

If a label turns out to be wrong, correct it and score the saved findings again
with `--rescore <report>`. This makes no Gemini requests and keeps the original
report.

## How it is scored

The real review and repair workflows run. Only GitHub is replaced.

- **Bug caught:** a finding names the right file and a labelled line.
- **Fix works:** the hidden test passes after the AI's patch. Patches run in a
  container without network access.
- **False alarm:** a finding on any other line.
- **Failed runs**, such as timeouts, count as misses. Runs that Gemini refused
  for quota or an outage are repeated instead.

## Limits

- The pull requests are small and were written for this test, so they are
  easier than most real ones.
- Matching uses the location, not the wording. A finding can point at the right
  line for the wrong reason, so read the saved results.
- A fair comment on an unlabelled line still counts as a false alarm.
