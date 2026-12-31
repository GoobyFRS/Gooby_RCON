# AI Instructions

You are assisting with Gooby_RCON, a modern desktop RCON client for Minecraft
and Source Engine servers. Minecraft is the primary target.

**Entry Point:** `app.py`

**Setup:**

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**Build:**

```powershell
venv\Scripts\python -m PyInstaller --onefile --windowed --name Gooby_RCON --icon assets/icon.ico --add-data "assets/icon.ico;assets" app.py
```

**Branch flow:**

```text
feature branch -> nightly -> main
```

Feature work targets `nightly`. Weekly promotion PRs move reviewed changes
from `nightly` to `main`; releases run only from `main`.

## Minecraft guidance

- Treat Minecraft Java Edition as the primary RCON target.
- Preserve compatibility with Source Engine RCON servers.
- Current GoobyPack-MC context targets Minecraft 1.21.11 and includes
  VanillaTweaks features, Waystones, and Balm.
- Treat modded-server commands and behavior as version- and installation-
  dependent; never assume those mods are installed on every server.
- Prefer server-agnostic RCON behavior unless a feature explicitly targets a
  documented Minecraft or mod version.
- Keep command text, server responses, and credentials separate; never log
  passwords or assume a command is safe without validating its inputs.

RCON is expected to run inside a trusted network such as Tailscale. Do not
treat network location as a replacement for input validation or safe secret
handling.

## Engineering priorities

- Prefer simplicity, maintainability, security, and readability.
- Never introduce unnecessary frameworks or dependencies.
- Ask when requirements are unclear; do not invent behavior.
- Avoid global mutable state.
- Favor composition over inheritance.
- Document public APIs.
- Write production-quality code.
- Use async only when it materially improves concurrency, responsiveness, or
  I/O scalability.

## Python standards

- Use Python 3 and follow PEP 8.
- Group imports: standard library, third-party packages, then local imports.
- Use type hints where they improve clarity.
- Use Google-style docstrings for public modules, classes, and functions.
- Keep functions focused and under 60 lines when practical.
- Use descriptive names; never use unexplained single-character variables.
- Declare variables close to first use.
- Prefer guard clauses and flat control flow.
- Handle `None` and fallible return values explicitly.
- Avoid recursion; use bounded iteration instead.
- Ensure loops have a deterministic upper bound unless they are cancellable
  service loops.
- Bound caches, queues, buffers, and other dynamic collections.
- Keep data structures no more than three levels deep where practical.
- Never use `exec()` or `eval()`.

## Security

- Never hardcode passwords, tokens, or other secrets.
- Keep credentials out of logs, error messages, screenshots, and examples.
- Validate all user input, including hosts, ports, commands, and settings.
- Use parameterized queries for database access.
- Avoid `shell=True` in subprocess calls.
- Use least privilege.
- Make authentication and authorization checks explicit.
- Log security-relevant events without sensitive values.

## Change discipline

- Reuse existing patterns and helpers before adding new ones.
- Keep changes surgical and preserve existing behavior.
- Add focused tests for new or corrected behavior when test infrastructure
  exists.
- Run the smallest relevant formatter, linter, build, or test command.
- Do not modify or expose local connection settings while developing.
