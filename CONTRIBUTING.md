# Contributing to Steer

Thanks for helping. Steer is a small, zero-build project: Python standard library, SQLite, plain CSS and plain JavaScript. Changes that keep it that way are the easiest to review and merge.

## Run it

You need Git and Python 3.11 or newer, on Linux or macOS. The JavaScript tests also need Node 22.13 or newer.

```bash
git clone https://github.com/dmthepm/steer.git
cd steer
python3 deck_pwa.py --demo --port 8788
# Wait for: Steer demo ready -> http://127.0.0.1:8788 (loopback-only, ephemeral sandbox)
# Then open http://127.0.0.1:8788
```

Demo mode is loopback-only and uses a throwaway database, so it is safe to run next to a real install. The command above uses port 8788 on purpose: a real install normally listens on 8787, and if the demo cannot start there, that address still opens your live deck. Only answer sample cards after you have seen the `Steer demo ready` line for the port you opened.

## Before you run the CLI from a checkout

If you already use Steer on this machine, a checkout's `./steer` shares `~/.local/state/desk` with your installed Steer. Even `./steer version` records the checkout's version there, and your real install then reports a version change on its next run. For that command, a separate state folder is enough:

```bash
STEER_STATE_DIR="$(mktemp -d)" ./steer version
```

`STEER_STATE_DIR` does not isolate the installer. `steer init` still writes its config and token under `$HOME/.local/state/desk`, links `$HOME/.local/bin/steer`, and with `--service` writes unit files under `$HOME`, whatever `STEER_STATE_DIR` says. To try the installer or `steer doctor` from a checkout, give the command a disposable home instead:

```bash
HOME="$(mktemp -d)" ./steer init --workspace app:App:app-orchestrator --service
```

Nothing in that home is enabled or started, and you can delete the folder afterwards.

## Check your change

Part of the suite exercises phone push and photo uploads, which need two optional packages. Install them in a virtual environment **outside** the checkout (the private-string test reads every text file under the checkout, including a virtual environment's packages):

```bash
python3 -m venv ../steer-venv
. ../steer-venv/bin/activate
python3 -m pip install cryptography Pillow
```

Then run these from the repo root:

```bash
python3 -W error::SyntaxWarning -m unittest discover -s tests -p "test_*.py"
node --test tests/*.mjs
node --test herdr/steer/tests/*.mjs
node --test edge/watchdog/test_watchdog.mjs
find static/js shared herdr/steer edge -name '*.js' -o -name '*.mjs' | xargs -n1 node --check
git diff --check
```

Things to know about the test environment:

- **Keep agent delivery isolated.** Steer's Python tests and Node test servers disable real terminal commands and gate deliveries. Use a fake transport or runner to assert a send. When starting Steer with a replacement environment, include `STEER_TEST_ISOLATION=1` so the child inherits the same restriction.
- **Use an ordinary home directory.** Some tests create folders under `$HOME` and then check that every parent folder is safe: owned sensibly, not world-writable, and listable. A `HOME` under `/tmp`, or under a parent you can enter but not list (mode `711`), makes dozens of these custody tests fail for reasons unrelated to your change. The same checks protect real installs, so they are not loosened for tests.
- **Some tests need Linux.** Tests that require execution by file descriptor or Linux-only `/proc` readers skip themselves on macOS and say why. The reply-delivery process checks run on both: through `/proc` on Linux and `libproc` on macOS, and a fake `libproc` exercises the macOS path on every OS.
- **Browser tests skip themselves** when no Chrome or Chromium is found, and say so in the output. They look in the usual Linux locations; elsewhere set `STEER_CHROME` to the browser's actual executable, for example `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` on macOS. If they were skipped, say so in your pull request.
- **One watchdog test is a CPU-time benchmark.** The "CPU budget" test in `edge/watchdog/test_watchdog.mjs` adds up the user and system CPU time the process spends on a push tick and compares it with fixed limits (median under 5 ms, p95 under 10 ms). The result depends on your CPU and on what else is running, so a miss on a busy machine is worth one re-run on a quiet one before you treat it as a regression.

## What CI checks

The workflow in `.github/workflows/test.yml` runs the commands above on every push and pull request.

- **Required for the workflow to succeed:** the two Ubuntu rows (Python 3.11 and 3.14). They run every check except the CPU-budget benchmark.
- **Advisory:** the "Watchdog CPU budget" job, which runs the benchmark on its own and publishes the measured CPU time in its job summary. A failure shows on the job, and the workflow still succeeds.
- **Nightly macOS:** `.github/workflows/macos-nightly.yml` runs the two macOS rows (Python 3.11 and 3.14, including `libproc` reply-delivery checks) nightly and on manual dispatch.

A failed workflow is a signal for the reviewer. Whether it blocks a merge is decided by the repository's branch rules, not by the workflow file.

## Rules that reviews enforce

The full list is in [`AGENTS.md`](AGENTS.md); read [`docs/DESIGN.md`](docs/DESIGN.md) before changing any UI. The ones that most often trip up a first change:

- **Zero build, zero CDN.** No npm packages, no bundler, no external scripts, fonts or stylesheets.
- **Static allowlist.** Every file served under `/static/` must be listed in `static_assets.py`. A new file that is not listed is not served.
- **Shared files are mirrored.** `shared/steer_core.js` and `shared/steer_bus.js` are copied byte-for-byte into `herdr/steer/`. Change both together.
- **Nothing private in the repo.** No private IP addresses, personal emails or names, private hostnames, or local home paths, in code, tests, docs or fixtures. `tests/test_steer_public.py` checks this.
- **A small CLI.** Prefer a flag on an existing verb, or a `steer doctor` check, over a new top-level verb. `AGENTS.md` section 4 has the bar for adding one.
- **UI changes need proof.** Check the change in `--demo` at 390×844 in all three themes, light and dark, with no console errors.

## Pull requests

- Keep each pull request to one change, with tests for the behaviour it adds or fixes.
- Say what you ran. If you could not run something, say that too.
- Report security problems privately, not in a public issue or pull request. [`SECURITY.md`](SECURITY.md) says how.
