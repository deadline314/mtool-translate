<p align="right"><b>English</b> | <a href="development.zh-TW.md">繁體中文</a> | <a href="development.zh-CN.md">简体中文</a></p>

# Development, building and releasing

[← Back to README](../README.md)

## Running from source

Python 3.10 or later (tkinter ships with Python for Windows).

```powershell
pip install -r requirements.txt
python app.py                 # MTool Translator
python app.py --serve         # Game translation center
python app.py --self-check    # Diagnostics, written to self-check.txt
```

## Commands

The `Makefile` is only a shortcut; all logic is in `build.py`. Without make, `python build.py …` does the same.

| Command | What it does |
|---|---|
| `make test` | Run every automated check (`python -m unittest discover -s tests -t .`) |
| `make build` | Build the folder version and the release zip (default; starts in about 0.6 s) |
| `make onefile` | Build a single exe (starts in about 1.7 s, more likely to trip antivirus) |
| `make center` | Build "翻譯中心" (translation center): opens straight into the game translation center, with the translator as a child window |
| `make release` | Release the next patch version (1.0.0 released → 1.0.1) |
| `make release VERSION=1.2.0` | Release a specific version (not older than the current one) |
| `make release-dry` | Rehearse: check and build only; no commit, tag or upload |
| `make publish TAG=v1.2.0` | Upload an already built zip to the GitHub release |
| `make icon` | Regenerate the program icon |
| `make clean` | Delete `build` and `dist` |

A build installs the packaging tools, runs every automated check, packages, then runs the packaged program's self-check (which really builds the main window). Any failing step stops it. Output goes to `dist\`.

## Release flow

`make release`:

1. Checks git: on main, nothing uncommitted, not behind the remote, version not yet released.
2. Sets the version number and commits it.
3. Runs every check and builds both programs (your settings and downloads in `dist` are kept).
4. Pushes the commit, tags it (for example `v1.0.1`) and pushes the tag.
5. Uploads both zips to the GitHub release (needs [GitHub CLI](https://cli.github.com/) and `gh auth login`).

- If the build fails, the new version number stays local. Fix the problem and run it again: the same version is released, with no skipped numbers.
- Pushing a tag also makes GitHub Actions build and upload. Local and Actions builds follow the same steps; an existing release gets its assets replaced.
- Every push to main and every PR runs all automated checks on Windows in GitHub Actions.
- The version number lives only in `__version__` in `translator/__init__.py`.

## Code layout

| Path | Contents |
|---|---|
| `translator/` | Translation core, independent of the UI |
| `translator/engines.py` | Translation services. To add one: write a subclass, register it in `_FACTORIES`, add an entry to `PROVIDERS`; the UI picks it up |
| `translator/pipeline.py` | Batching, thread pool, retries, circuit breaker, saving, resuming, term extraction |
| `translator/formats.py` | Translation file formats (subclass `TranslationFormat`) |
| `translator/text.py` | Control-code masking, response parsing, glossary handling |
| `games/` | Engine adapters for the translation center. To add an engine: subclass `Adapter` in `games/base.py` (detect / is_installed / install) and add it to `ADAPTERS` in `games/__init__.py` |
| `games/unity.py`, `unity_text.py`, `mtt_font.cs` | Unity: install XUnity, extract text for pre-translation, Unity 6 missing-glyph plugin |
| `games/rpgmaker.py`, `rpgmaker_text.py`, `mtt_translate.js` | RPG Maker: plugin install, text extraction, in-game text swapping |
| `games/wolf.py`, `wolf_sjis.py` | WOLF: unpack, write back, Shift-JIS glyph borrowing |
| `games/clickteam.py`, `tyrano.py`, `pgmmv.py`, `twofish.py` | Other engines; `twofish.py` decrypts Pixel Game Maker MV data |
| `games/names.py` | Name unification |
| `games/others.py`, `procwatch.py` | Detection-only engines, watching games start and stop |
| `hub.py`, `center.py` | Translation center window and its entry point |
| `game_server.py` | Live translation server for games (only `127.0.0.1:6000`) and the batch relay |
| `local_model.py`, `service_picker.py` | Local model download and startup, the service picker window |
| `batch_translate.py` | Translate every game in a folder |
| `app.py`, `ui_widgets.py` | MTool Translator UI, hover help, drag and drop |
| `settings.py`, `runtime.py` | Settings, storage location, bundled resources, self-check |
| `build.py`, `Makefile`, `.github/workflows/` | Packaging, releasing, CI |
| `tests/` | Automated checks. Services are simulated with local fake servers; UI tests drive a real window |
| `pm/` | Development tickets (requirements, acceptance, test steps) |

## Local files

- `settings.json`: UI settings and API keys, stored in plain text on your PC and listed in `.gitignore`.
- `.env`: your game folders in `GAME_DIRS`; see `.env.example`. Not committed.
- `downloads\`: cached BepInEx, XUnity, font bundles, llama.cpp and models. Not committed.
