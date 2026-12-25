# AGENTS.md

## Repo shape

- Full-stack app: FastAPI backend (`backend/open_webui/`) + SvelteKit static SPA (`src/` -> `build/`). FastAPI serves the built SPA from `build/` (`FRONTEND_BUILD_DIR`) and can start API-only if `build/` is absent.
- Fork-specific additions live in `Dockerfile.custom`, `docs/deployment/custom-lightweight-image.md`, `docs/features/model-image-optimization.md`, and the manually dispatched `.github/workflows/custom-image.yaml`.

## Setup and dev

- Backend: Python 3.11–3.12. From repo root, `uv sync` installs dependencies and the editable `open_webui` package. Then run `cd backend && ./dev.sh` with the venv active; it sets dev CORS and starts uvicorn with `--reload` on :8080. It assumes `open_webui` is importable, so run it from `backend/`.
- Frontend: Node 22 (engines allow 18.13–22). Use `npm install --force`; `npm run dev` serves :5173 and proxies `/api`, `/ws`, `/ollama`, `/openai`, `/oauth` to `WEBUI_BACKEND_URL` (default `http://localhost:8080`).
- The backend auto-loads `.env` from the repo root (copy `.env.example`).
- `npm run dev`/`build` first run `crypto:verify` and `pyodide:fetch`. Pyodide downloads into gitignored `static/pyodide/` and needs network on first run. `npm run build` is memory-heavy (script sets a 12 GB heap).

## Verification

- Frontend tests: `npm run test:frontend` (Vitest, `--passWithNoTests`). Single file: `npx vitest run src/lib/components/workspace/common/versionDiff.test.ts`.
- Backend tests are sparse. Run `pytest` from `backend/` (e.g. `cd backend && pytest open_webui/utils/images/test_outbound.py`) so `open_webui` imports, or ensure the package is installed / set `PYTHONPATH=backend`.
- Typecheck: `npm run check`. `npm run lint` additionally runs ESLint `--fix` and pylint on `backend/`.
- Frontend CI runs `npm run format`, `npm run i18n:parse`, `git diff --exit-code`, then `npm run build`. Run format and `i18n:parse` before finishing UI changes; they rewrite many locale files.
- Backend CI runs `ruff format --check . --exclude .venv --exclude venv` and `ruff check --select=F --ignore=F401,F403,F405,F541,F811,F841 .`. Pre-commit runs `ruff --fix` + `ruff format` on `backend/`.
- Never hand-edit `backend/requirements*.lock` or `requirements-licenses.json`. After changing `backend/requirements*.txt`, run `backend/update-locks.sh` (CI checks for no diff). Keep shared pins in `requirements-custom.txt` aligned with `requirements.txt`.

## Backend conventions

- Entrypoint is `backend/open_webui/main.py`: FastAPI routers in `routers/` mounted at `/api/v1/*` (plus `/ollama`, `/openai`), Socket.IO at `/ws`. Data access lives in `models/*.py` (SQLAlchemy async + Pydantic); feature helpers in `utils/`; retrieval in `retrieval/`.
- Runtime settings are env defaults defined in `config.py`, mapped to dotted DB-backed keys in `DEFAULT_CONFIG`, and seeded into the DB once; saved admin settings override env afterward. For a new setting, add the env default and `DEFAULT_CONFIG` entry, then read/write via `Config` or the owning router (see `model_images.optimize.*`, `rag.page_images.*`).
- Schema changes need an Alembic revision in `backend/open_webui/migrations/versions/`. Migrations auto-apply at startup while `ENABLE_DB_MIGRATIONS` is true (default). Run Alembic from `backend/open_webui/` (`alembic.ini` and `prepend_sys_path = ..`).
- Python style from `pyproject.toml`: ruff line length 120, single quotes, McCabe complexity limit 10, and import_conventions bans `from ast import ...` / `from datetime import ...`.

## Frontend conventions

- SvelteKit SPA with `adapter-static`: routes in `src/routes/`, components in `src/lib/components/`, API clients in `src/lib/apis/<resource>/index.ts` using `WEBUI_API_BASE_URL` from `$lib/constants`, stores in `src/lib/stores/`.
- Svelte 5 is installed, but most components use legacy syntax (`export let`, stores). Follow surrounding style; don't convert files to runes.
- i18n: use `$i18n.t('literal')`; i18next-parser only extracts literal keys. For dynamic keys add an explicit `// $i18n.t('Key')` comment (see `versionDiff.svelte`). English source is `src/lib/i18n/locales/en-US/translation.json`; `npm run i18n:parse` updates all locales and runs the placeholder checker/fixer.
- For frontend changes, ensure i18n entries have real translations. Keep i18n changes separate from other changes, and push them together.
- Prettier: tabs, single quotes, no trailing commas, print width 100, LF. Tailwind 4 via `@tailwindcss/postcss` (`src/tailwind.css`, `src/app.css`).

## Encryption artifact

- `src/lib/encryption/vendor/` is generated from `crypto/encryption/` (Rust/WASM) and checksummed by `src/lib/encryption/vendor/manifest.json`. `npm run crypto:verify` runs before dev/build and fails if source or artifacts changed. Don't hand-edit vendor files; rebuilding requires `cargo`, the wasm32 target, and `wasm-bindgen` via `scripts/encryption/build.py`.
