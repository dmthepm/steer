# Contributing to Steer

Thanks for helping. Steer is a small, zero-build project: Python standard library, SQLite, plain CSS and plain JavaScript. Changes that keep it that way are the easiest to review and merge.

## Run it

You need Python 3.11 or newer. Node is needed only for the JavaScript tests; the browser tests among them need Node 22 or newer.

```bash
git clone https://github.com/dmthepm/steer.git
cd steer
python3 deck_pwa.py --demo
# Open http://127.0.0.1:8787
```

Demo mode is loopback-only and uses a throwaway database, so it is safe to run next to a real install.

## Before you run the CLI from a checkout

If you already use Steer on this machine, point the checkout at its own state folder first:

```bash
export STEER_STATE_DIR="$(mktemp -d)"
./steer version
```

Without this, a checkout's `./steer` shares `~/.local/state/desk` with your installed Steer. Even `./steer version` records the checkout's version there, and your real install then reports a version change on its next run.

## Check your change

Run these from the repo root. They are the same checks CI runs.

```bash
python3 -W error::SyntaxWarning -m unittest discover -s tests -p "test_*.py"
node --test tests/*.mjs
node --test herdr/steer/tests/*.mjs
node --test edge/watchdog/test_watchdog.mjs
find static/js shared herdr/steer edge -name '*.js' -o -name '*.mjs' | xargs -n1 node --check
git diff --check
```

Four things about the test environment:

- **Use an ordinary home directory.** Some tests create folders under `$HOME` and then check that every parent folder is safe: owned sensibly, not world-writable, and listable. A `HOME` under `/tmp`, or under a parent you can enter but not list (mode `711`), makes dozens of these custody tests fail for reasons unrelated to your change. The same checks protect real installs, so they are not loosened for tests.
- **Browser tests skip themselves** when no Chrome or Chromium is found. Set `STEER_CHROME=/path/to/chrome` to point at one.
- **Install the two optional packages.** Steer runs on the standard library alone, but part of the suite exercises phone push and photo uploads and fails without them: `python3 -m pip install cryptography Pillow`.
- **Use an interpreter installed at a fixed path** (your system Python or a pyenv build). A few tests copy the Python binary, and a relocatable build such as a uv-managed Python cannot find its standard library after being copied.

One test in `edge/watchdog/test_watchdog.mjs` checks a CPU budget in wall-clock milliseconds. It can fail on a busy machine; re-run it when the machine is quiet before treating it as a real failure. CI skips that one test by name.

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
