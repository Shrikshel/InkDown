<p align="center">
  <img src="./logo-light.png" alt="InkDown logo" width="220">
</p>


# InkDown

**InkDown** (`inkdown` / `id`) is a standalone Python CLI tool and local Web Studio that turns GitHub-flavored Markdown into polished, print-aware PDFs (or standalone HTML). It uses Markdown-it for Markdown, Pygments for syntax highlighting, Jinja2 for HTML assembly, and WeasyPrint for HTML/CSS pagination and PDF output. It does not depend on a VS Code extension.

## Install

Use Python 3.9 or newer. On Linux, WeasyPrint may require system libraries for Pango, HarfBuzz, and related text rendering components; see the [WeasyPrint installation guide](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html#installation).

### Install as a standalone CLI command (`inkdown` / `id`)

Installing the package exposes both **`inkdown`** and the short **`id`** alias:

```bash
# Recommended: isolated global CLI install
pipx install .
# or with uv:
uv tool install .
```

### Local development setup

```bash
python -m venv .venv
source .venv/bin/activate             # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt
# Editable install for `inkdown` and `id` on PATH inside the venv:
python -m pip install --no-build-isolation -e .
```

Ubuntu and Ubuntu Mono are preferred when installed. DejaVu Sans and DejaVu Sans Mono are used as dependable fallbacks.

## Usage

Both `inkdown` and `id` invoke the exact same CLI:

```bash
inkdown --ui                                             # Launch interactive real-time Web UI
id document.md --ui                                      # Open document.md directly in the Web UI
inkdown document.md
inkdown document.md --theme ocean --toc
inkdown docs/ -r -o pdfs/                                # Batch-convert a folder recursively
inkdown docs/ --merge --toc --duplex --punch-mark -o packet.pdf   # Merge into a bound, punch-ready PDF
cat notes.md | inkdown - -o notes.pdf                    # Read from stdin
cat notes.md | inkdown - -o - > notes.pdf                # Pipe stdin to stdout
inkdown document.md --watch                              # Auto-rebuild on save
inkdown document.md --html                               # Export standalone styled HTML
inkdown document.md --landscape --columns 2              # 2-column cheat-sheet layout (auto 6mm side margins)
inkdown document.md --paper A5 --margins 8,10            # Custom margins in mm (1-4 values)
inkdown document.md --line-numbers                       # White code blocks (default) with line numbers
inkdown document.md --tint --dark-code                   # Opt into tinted backgrounds & dark code blocks
inkdown document.md --no-notes --no-stamp                # Omit trailing note lines & footer stamp
inkdown document.md --notes-style dots                   # Use dot-grid note lines (ruled|dots|grid|blank)
inkdown document.md --stats --dry-run                    # Inspect stats & page count without writing
inkdown --list-themes
```

You can also invoke it without installing via `python inkdown.py ...` or `python -m inkdown ...`.

## Docker

### Quick Deploy (Copy & Paste)

To deploy InkDown anywhere using the published GHCR container image without cloning the repository, save these two files in an empty directory (for example `mkdir inkdown && cd inkdown`):

**`docker-compose.yml`**

```yaml
services:
  inkdown:
    image: ${INKDOWN_IMAGE:-ghcr.io/shrikshel/inkdown:latest}
    container_name: ${INKDOWN_CONTAINER_NAME:-inkdown}
    ports:
      - "${INKDOWN_BIND_IP:-127.0.0.1}:${INKDOWN_PORT:-8484}:8484"
    volumes:
      - ${INKDOWN_WORKSPACE_DIR:-./workspace}:/workspace
      - ${INKDOWN_TMP_DIR:-./tmp}:/tmp/inkdown
    environment:
      TZ: ${TZ:-UTC}
      INKDOWN_WORKSPACE: /workspace
      INKDOWN_TEMP_DIR: /tmp/inkdown
      INKDOWN_ALLOW_DISK: ${INKDOWN_ALLOW_DISK:-1}
      TMPDIR: /tmp/inkdown
    restart: ${INKDOWN_RESTART_POLICY:-unless-stopped}
```

**`.env`** (also committed as [`.env.example`](.env.example)):

```dotenv
INKDOWN_IMAGE=ghcr.io/shrikshel/inkdown:latest
INKDOWN_CONTAINER_NAME=inkdown
INKDOWN_RESTART_POLICY=unless-stopped

INKDOWN_BIND_IP=127.0.0.1
INKDOWN_PORT=8484

INKDOWN_WORKSPACE_DIR=./workspace
INKDOWN_TMP_DIR=./tmp

INKDOWN_ALLOW_DISK=1
TZ=UTC
```

Log in to GHCR (if the package is private), create your host directories so they match your user permissions, and start InkDown:

```bash
echo "$GHCR_TOKEN" | docker login ghcr.io -u YOUR_GITHUB_USERNAME --password-stdin
mkdir -p workspace tmp
docker compose up -d
```

Then open [http://127.0.0.1:8484](http://127.0.0.1:8484) (or your configured `INKDOWN_BIND_IP:INKDOWN_PORT`).

- **`INKDOWN_WORKSPACE_DIR` -> `/workspace`** (`INKDOWN_WORKSPACE`): default directory scanned on startup and when loading a workspace folder.
- **`INKDOWN_TMP_DIR` -> `/tmp/inkdown`** (`INKDOWN_TEMP_DIR`, `TMPDIR`): bind-mounted temp directory where browser-opened `.md` files, opened folders, dropped folders, and new UI tabs are stored.
- **`INKDOWN_BIND_IP` + `INKDOWN_ALLOW_DISK=1`**: binds container port `8484` on `127.0.0.1` by default (switch to `0.0.0.0` in `.env` for LAN access) while allowing the container (`--host 0.0.0.0`) to browse/import/save inside mounted folders (also available via `--allow-disk-access`).

### Build locally from source

If deploying from a local clone instead of pulling from GHCR:

```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

### Running CLI commands inside Docker (`docker exec`)

Because the running container's working directory is `/workspace` (mapped from `./workspace` on your host) and includes both `inkdown` and `id`, you can paste any command generated by the UI's **Copy CLI** button directly into `docker exec`:

```bash
# Run a copied UI CLI command against a file in ./workspace
docker exec -i inkdown inkdown "notes.md" --layout compact --paper "A4" --no-tint --light-code --notes-style ruled

# Same command using the short `id` alias
docker exec -i inkdown id "notes.md" --theme nord --toc -o "notes.pdf"

# Or pipe stdin from host into the running container and capture PDF output
cat notes.md | docker exec -i inkdown inkdown - -o - > notes.pdf
```

If you need a one-off container without keeping the UI running:

```bash
docker compose run --rm inkdown /workspace/notes.md -o /workspace/notes.pdf
```

### Private GHCR image (GitHub Actions)

[`.github/workflows/docker-ghcr.yml`](.github/workflows/docker-ghcr.yml) runs the full unit test suite and publishes a multi-arch (`linux/amd64`, `linux/arm64`) image to `ghcr.io/<owner>/<repo>` using `GITHUB_TOKEN` (`packages: write`) on pushes to `main`/`master` and `v*` tags.

- Because the workflow inherits the repository's `org.opencontainers.image.source` label, packages pushed from a **private repository** are private by default on GHCR.
- Ensure **Settings → Actions → General → Workflow permissions** allows reading/writing packages if restricted by organization policy.

## Frontmatter & Configuration

Documents can include optional YAML-style frontmatter at the top of the file:

```yaml
---
title: Java Fundamentals
subtitle: Interview Prep Notes
author: Your Name
date: 2026-12-09
theme: nord
toc: true
duplex: true
---
```

Optional user-wide defaults can live in `~/.config/inkdown/config.toml` (or at `$INKDOWN_CONFIG`):

```toml
theme = "nord"
layout = "compact"
paper = "A4"
toc_depth = 3
duplex = false
```

Precedence is: **CLI flags > document frontmatter > config file > built-in defaults**. Pass `--no-config` to ignore the config file.

## Features

- **Extended Markdown**: GitHub tables, strikethrough, task lists, footnotes (`[^1]`), definition lists, subscript (`H~2~O`), superscript (`x^2^`), `!!! note` admonitions, and GitHub/Obsidian callouts (`> [!NOTE]`, `> [!TIP]`, `> [!IMPORTANT]`, `> [!WARNING]`, `> [!CAUTION]`).
- **Syntax Highlighting**: Language-aware highlighting via Pygments with white-background code blocks enabled by default (`--dark-code` enables dark theme code blocks), plus optional `--line-numbers`. Unlabeled fences render as plain text unless `--guess-lang` is passed; short blocks avoid splitting across pages while long blocks break naturally.
- **Sixteen Palettes + Custom Overrides**: Crimson, Ocean, Forest, Lavender, Sunset, Emerald, Midnight, Nord, Dracula, Monokai, Solarized, Tokyo Night, Catppuccin, Gruvbox, Rose Pine, and Sakura—with white page/element backgrounds enabled by default for clean printing (`--tint` enables tinted backgrounds), plus `--theme-file` for custom `:root` CSS variables and `--font` / `--mono-font` overrides.
- **Book & Duplex Printing**: `--toc` / `--toc-depth` with printed page numbers, `--merge` to combine multiple documents with unified anchors/footnotes/TOC, `--duplex` inner binding gutters and mirrored headers/footers, `--punch-mark` half-page edge alignment ticks for 2-hole punches, `--landscape`, `--columns` (automatically minimizing side margins to `6mm`), configurable `--margins` (1–4 values in mm), and automatic trailing note fillers (`--notes-style ruled|dots|grid|blank`, `--no-notes` to disable) that fill any remaining space on even pages or expand odd-ending documents onto a facing even page.
- **Interactive Web UI (`--ui`)**: Modern responsive local print studio (`http://127.0.0.1:8484` by default, configurable with `--host` / `--port` / `--no-open`) featuring:
  - Auto-loads `*.md` from the current directory (or pass a file/folder on CLI), plus **Open Folder**, **Load Path**, and folder drag-and-drop.
  - **Safe copy-on-load editing**: edits stay strictly in memory with diff inspection, one-click revert, and explicit confirmation before overwriting any original file on disk (plus optional Git diff & single-file commit support when inside a Git repo).
  - **Tabbed, scrollbar-free inspector** (`Theme`, `Page`, `Print`, `Code`), 1-click presets, visual theme/paper/notes cards, **Quick Render (`On` / `Off`)** with a manual **Generate** button, loader overlay, mobile bottom navigation/sheet, instant browser Print, PDF/HTML/Markdown download, and CLI/`config.toml` export.
- **CLI Workflows**: Batch directory conversion (`-r`/`--recursive`), stdin/stdout (`-` / `-o -`), `--watch`, `--html` export, `--stats`, and `--dry-run`.

## Troubleshooting

- **WeasyPrint reports missing shared libraries:** install the platform dependencies listed in its installation guide, then reinstall the Python requirements.
- **Images are missing:** use paths relative to the Markdown file (or current directory when reading from stdin), and confirm the files exist. Remote images require network access when generating the PDF.
- **A code fence is not highlighted:** add a lexer name after the opening fence (for example, ```` ```python ````), or pass `--guess-lang`. Unsupported names render as plain text.
- **Fonts differ between systems:** install Ubuntu and Ubuntu Mono, or pass `--font` / `--mono-font` to choose installed system fonts.

## Project layout

```text
.github/
  workflows/docker-ghcr.yml  # CI tests + multi-arch GHCR publish workflow
Dockerfile                   # Python 3.12 + WeasyPrint runtime container image
docker-compose.yml           # Copy-pasteable GHCR Compose deployment file
docker-compose.build.yml     # Local Dockerfile build Compose override
.env.example                 # Template environment variables for deployment (.env)
.dockerignore                # Docker build context exclusions
pyproject.toml               # PEP 621 package & CLI entry point metadata (`inkdown`, `id`)
inkdown.py                   # direct script entry point
inkdown/
  __init__.py                # package version
  __main__.py                # `python -m inkdown` entry point
  cli.py                     # CLI, CSS assembly, merge, pagination, watch mode
  frontmatter.py             # frontmatter parser and metadata banner
  markdown_ext.py            # Markdown plugins, callouts, TOC, stats, highlighting
  themes.py                  # curated palette definitions
  git_utils.py               # non-destructive diff and optional Git helpers
  web.py                     # local HTTP server, directory loader, and confirmed save APIs
  web/                       # self-contained studio HTML, CSS, and JS assets
  styles/document.css        # base print and syntax-highlighting stylesheet
  templates/document.html    # HTML document shell
workspace/                   # bind-mounted default workspace directory (.gitkeep)
tmp/                         # bind-mounted temp import directory (.gitkeep)
tests/
  test_inkdown.py            # unit and integration tests
requirements.txt
```
