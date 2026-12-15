# Claude Voice Bridge

An MCP server that lets claude.ai (web, mobile voice mode) drive real Claude Code terminals on a VPS.
Start with README.md.

## Rules

- Run the tests before a commit: `cd app && python3 -m unittest discover -s tests`.
- The server and the gate use only the Python standard library (3.10+). Keep it that way.
- Every setting comes from an environment variable read in `app/settings.py`, `app/tools_term.py` or
  the top of `app/bin/term_gate.py`. Do not hard-code paths, users or hosts.
- Never write a real token in tests. Build token-shaped strings from pieces (`"ghp_" + "a" * 36`).
- A new tool needs: an entry in `EXPECTED_TOOLS` (`app/tests/support.py`), `READ_ONLY` or `DESTRUCTIVE`
  in `app/tests/test_mcp_protocol.py` when it applies, a gate op if it touches the terminals, and tests.
- Anything the gate accepts is reachable by whoever has the password. Validate every argument in the
  gate itself, never only in the server.
- `install.sh` must stay safe to run again: each step replaces only what it owns.
