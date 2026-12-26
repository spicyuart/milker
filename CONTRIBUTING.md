# Contributing

Thanks for helping. Small, focused pull requests are easiest to review.

## Set up

```sh
git clone https://github.com/<you>/milker
cd milker
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

Python 3.10 or newer. `lsof` must be installed (the port-busy check uses it).

## Run the checks

```sh
.venv/bin/python -m pytest -q
.venv/bin/ruff check src tests
```

CI runs both on Python 3.10 and 3.12. Fork pull requests run CI too. No secrets are needed.

## Tests without hardware

Tests never need a board. `tests/fakes.py` has two fakes:

- `FakeUBoot` opens a pty and acts like a serial U-Boot. It answers `printenv`, `loady` and `sf`, and it can corrupt a transfer on purpose. Its `flash` bytearray lets you check what was written.
- `FakePower` records on/off events so a test can check the order.

`tests/conftest.py` wires them up as fixtures. Copy a nearby test and change it. If you add a U-Boot command, teach `FakeUBoot` about it in the same pull request.

## Add a power backend

1. Subclass `Power` in `src/milker/power.py`. Fill in `_on`, `_off` and `_status`. Read settings from `self.cfg`.
2. Add it to the `BACKENDS` dict at the bottom of the file.
3. Document it in the README list and in `config.example.toml`.
4. Add a test. Mock the network or the library. Do not call real devices.

Optional libraries go in an extra in `pyproject.toml`, and you import them inside the method so the base install stays small.

## Add a target profile

A profile is a TOML table, `[profiles.NAME]`. It sets the port, baud, prompt regex, power backend, `flash_windows` and `protected_ranges`. Add an example for a new board to `config.example.toml`, with the bootloader and env ranges marked protected. Say in the pull request how you found the ranges.

## Flash safety rule

Any new command that can write flash must go through the guard in `src/milker/safety.py`. Call `Guard.check(cmd)` before the command is sent. If your command uses a new way to write flash, teach `Guard._classify` about it.

Add tests that show the guard refuses it with `allow_flash_write = false`, without `--i-understand`, and over a protected range. A pull request that bypasses the guard will not be merged.

## Commits and pull requests

- Branch from `main`. One change per pull request.
- Write short commit messages in plain words. Say what changed.
- Add or update tests for new behavior. Update the README if a command or option changes.
- Fill in the pull request template. Say which board you tested on, or say "no hardware".
- Do not reformat code you did not change.
- No em dashes in docs. Short sentences.

Pull requests are squash merged.

## Reporting bugs and asking for a device

Use the issue forms. For a bug, include the output of `milk --version`.

## Conduct

See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
