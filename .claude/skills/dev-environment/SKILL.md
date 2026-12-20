---
name: dev-environment
description: Run things locally for the Hall of Fame bot - the Python interpreter (conda env hof313, not on PATH), the unit tests, a single test, the reaction stress harness and how to read its output, and the server statistics report (synthetic or live database, and what to check when the database cannot be reached). Use when asked to "run the tests", "stress test", "generate the stats/graphs", or whenever a command needs Python.
---

# Development environment

## Python

Python is **not on PATH** (`python` opens the Microsoft Store stub). The project interpreter is the
Anaconda env `hof313` (Python 3.13, same as CI):

```bash
/c/Users/lukas/.conda/envs/hof313/python.exe
```

In PowerShell: `& "C:\Users\lukas\.conda\envs\hof313\python.exe"`. Use it directly; do not search the
disk for `python.exe`, and do not tell the user Python is missing. All conda envs are listed in
`C:\Users\lukas\.conda\environments.txt`. For scripts that print emoji, set `PYTHONIOENCODING=utf-8`,
or Windows' cp1252 console raises `UnicodeEncodeError`.

## Unit tests

From the repo root, exactly as CI runs them:

```bash
/c/Users/lukas/.conda/envs/hof313/python.exe -m unittest discover -s tests -t .
/c/Users/lukas/.conda/envs/hof313/python.exe -m unittest tests.test_commands          # one module
/c/Users/lukas/.conda/envs/hof313/python.exe -m unittest tests.test_commands.<TestClass>.<test_name>  # one test
```

- The "Setting up databases... / Creating ... table" lines are normal output, not errors. Read the
  summary line (`OK` or `FAILED (...)`).
- In PowerShell, output on stderr makes the tool report a failure even when the run passes, so trust
  the summary, not the exit status.
- Tests use fakes (`tests/fakes.py`), so no bot token or Postgres is needed. Never point a test at the
  production database or read production secrets.
- The exception is `tests/integration`, which runs the real SQL behind deleting a member's data and the
  opt-out. It is skipped unless `HOF_TEST_DATABASE_URL` is set, and CI runs it against its own
  PostgreSQL service. Locally, never use the development bot's database for it: start a throwaway
  cluster from the installed PostgreSQL 18 binaries in a scratch folder instead, then stop it after.

  ```bash
  B="/c/Program Files/PostgreSQL/18/bin"; D="<scratch folder>/pgdata"
  "$B/initdb" -D "$D" -U hoftest --auth=trust -E UTF8 --no-locale
  "$B/pg_ctl" -D "$D" -o "-p 55432" -l "$D.log" -w start
  HOF_TEST_DATABASE_URL="host=localhost port=55432 user=hoftest dbname=postgres" /c/Users/lukas/.conda/envs/hof313/python.exe -m unittest discover -s tests -t .
  "$B/pg_ctl" -D "$D" -w stop
  ```
- The user often pastes output from PyCharm's test runner. It is the same suite, so find the cause in
  the traceback (a missing import in a test has happened before), fix it, and confirm with the command
  above.

## Stress harness

`tests/stress/reaction_storm.py` drives the real reaction handler with hundreds of concurrent
reactions. It is not part of the unit suite; run it on purpose. `tests/stress/README.md` explains every
number.

```bash
/c/Users/lukas/.conda/envs/hof313/python.exe tests/stress/reaction_storm.py --scenario spread
/c/Users/lukas/.conda/envs/hof313/python.exe tests/stress/reaction_storm.py --scenario storm --events 2000 --concurrency 100
```

Run both `storm` (one viral post: tests the locks) and `spread` (many posts: tests the pool). A healthy
run has `dropped 0` and passes all invariants. If events are dropped, rerun with `--pool-size` well above
`--concurrency`: if the drops disappear, the pool is the bottleneck, not the locks.

## Server statistics report

Run from `src/`. It needs `matplotlib` and `numpy`, which are deliberately not in `requirements.txt`:

```bash
cd src
/c/Users/lukas/.conda/envs/hof313/python.exe server_stats.py --synthetic   # no database, seeded production-scale data
```

Output goes to `graphs/<UTC timestamp>/`, with a CSV next to each chart.

- **Which database** follows `DEV_TEST` in `.env`, like the bot: `DEV_TEST=True` reads the `*_LOCAL`
  variables. Reporting on the live fleet means running without `DEV_TEST`. Do not print or echo
  `.env` values.
- **Live data goes through an SSH tunnel.** The live database runs on the Raspberry Pi and accepts
  connections only from the Pi itself, so the report reaches it through a tunnel from this PC's port
  15432 to the Pi's 5432. Port 5432 on this PC belongs to the local development database (the
  `postgresql-x64-19` service), so the tunnel uses another one. Use Windows' own `ssh.exe`: the Pi
  accepts key logins only, and the key is held by the Windows SSH agent, which Git Bash's `ssh` cannot
  use. `zenix` is the Pi's host alias in `~/.ssh/config`.
  1. Start the tunnel in the background (`run_in_background`) and leave it running for the report:
     ```bash
     /c/Windows/System32/OpenSSH/ssh.exe -N -o BatchMode=yes -o ExitOnForwardFailure=yes -L 15432:localhost:5432 zenix
     ```
  2. Run the report pointed at the tunnel. `environment.py` leaves a variable that is already set
     alone, so the command overrides `.env` for the one run without touching it: `DEV_TEST=False`
     selects the production settings even when `.env` has `DEV_TEST=True` (which would otherwise
     read the `*_LOCAL` variables and ignore `POSTGRES_HOST`), and `POSTGRES_HOST=localhost` points
     them at the tunnel. The connection settings carry no port, so libpq takes it from `PGPORT`:
     ```bash
     cd src
     DEV_TEST=False POSTGRES_HOST=localhost PGPORT=15432 /c/Users/lukas/.conda/envs/hof313/python.exe server_stats.py
     ```
  3. Stop the tunnel when the report is done (TaskStop on its task id).
- **When the report cannot connect**, check the tunnel's output first:
  - It exited with `Permission denied (publickey)`: key authentication failed. Check both causes: the
    tunnel was started with the Windows `ssh.exe` above rather than Git Bash's `ssh`, and the Windows
    SSH agent is running and holds the key configured for `zenix` (`ssh-add.exe -l` lists the keys
    it holds; compare with the `IdentityFile` in `~/.ssh/config`). If the agent holds no key, ask the
    user to add it; it needs their passphrase.
  - It exited with `cannot listen to port: 15432`: something else holds that port. Pick another one
    for both `-L` and `PGPORT`.
  - It timed out: the Pi is off or unreachable. Say so, and do not guess another device's IP as the
    replacement.
  - It is running, but the report connects to the wrong database or is refused: `DEV_TEST=False`,
    `POSTGRES_HOST` or `PGPORT` is missing from the command, so the report used the local settings,
    went to port 5432 on this PC, or went to the Pi's address, which is closed to the network.
- **A chart that looks too uniform** (a cohort column always 100%, a flat line) is usually a
  measuring-point bug in `stats/metrics.py`, not real data. Check when each value is sampled. The maths
  lives in `stats/metrics.py` without plotting imports, so it is covered by
  `tests/test_stats_metrics.py`; fix it there with a test.
- **The script exits silently** (no output at all, exit code 127 in Git Bash, `-1066598273` /
  `0xc06d007f` in PowerShell) means the environment's BLAS cannot load, not a bug in the report: the
  crash hits at the first matplotlib draw, before buffered prints are flushed. Confirm with
  `python.exe -X faulthandler -c "import numpy as np; np.dot(np.eye(3), np.eye(3))"`. conda-forge's
  MKL build of `libblas` fails this way on this machine, so `hof313` uses OpenBLAS. If a later
  `conda install` brings MKL back, switch again:
  ```bash
  /c/Users/lukas/miniforge3/Scripts/conda.exe install -n hof313 -y "libblas=*=*openblas"
  ```
