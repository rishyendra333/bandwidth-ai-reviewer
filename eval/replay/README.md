# Replay set

Real pull requests from an open-source repo, used as the acceptance gate (see docs/spec.md → Evaluation).
Each case is a YAML file:

```yaml
repo: https://github.com/<owner>/<repo>.git
base: <base sha>
head: <head sha>
held_out: false
notes: one line on what the later fix commit shows (with its link)
expected:
  - symbol: path/to/file.py:changed_function
    change: [behavior]
    affected: ["path/to/caller.py:caller_function"]
expected: []          # for clean cases
```

Find candidates with `uv run python eval/mine.py --repo <path-to-clone>`, confirm each one by hand,
and have a second person check it. Mark a random third as `held_out: true` before tuning anything.
