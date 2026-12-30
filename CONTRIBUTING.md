# Contributing

Bug reports, corrections and tests on hardware we do not have are all useful. Contributions are accepted under the [MIT licence](LICENSE).

## Reporting a problem

Open an issue with what you did, what you expected and what happened. `kryptos-core doctor --support-bundle bundle.zip` collects the technical details and removes names, paths, addresses and keys; look inside before you attach it. For a security problem, follow [SECURITY.md](SECURITY.md) and do not open a public issue.

## Working on the code

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and, for the interface, Node.js 20.

```bash
uv sync --extra dev --extra ocr
npm --prefix workspaces/offline-chat/web ci
npm --prefix workspaces/offline-chat/web run build
```

| Folder | Contents |
| :--- | :--- |
| `workspaces/local_llm_core/` | The gateway: routes, security, documents, models, filter, desktop window, and their tests |
| `workspaces/offline-chat/web/` | The interface (React, TypeScript). The compiled files in `dist` are part of the repository |
| `workspaces/tests/` | Tests that go through the whole program |
| `prompts/`, `config/`, `models/` | Ready instructions, settings and model catalogue |
| `scripts/`, `launcher/`, `installer/` | Checks, packaging and Windows starters |
| `docs/` | Guides. `USER_GUIDE.md` and `GUIDA.md` say the same things in English and Italian |

## Rules that do not change

1. The gateway listens on this computer only.
2. No telemetry, and no script, font or image loaded from the internet.
3. Conversations and temporary documents are not written to disk. What is saved is saved because the user asked, and the screen says so.
4. No code that runs commands proposed by a model.
5. No model files, engine programs, keys, `.env` files or personal data in the repository.
6. Every text of the interface exists in English and in Italian.

## Before a pull request

```bash
uv run --extra dev --extra ocr pytest -q
npm --prefix workspaces/offline-chat/web run build
uv run python scripts/privacy_audit.py --strict
uv run python scripts/prepare_public_release.py --check
```

Add a test for what you change, commit `web/dist` if you touched the interface, and write in the changelog what changes for the people who use the program.
