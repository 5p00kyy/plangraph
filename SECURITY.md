# Security policy

## Reporting a vulnerability

Please report security problems **privately**, not in a public issue. Use GitHub's private vulnerability reporting for this repository:

1. Go to the **Security** tab of <https://github.com/5p00kyy/plangraph>.
2. Choose **Report a vulnerability** (a private security advisory).
3. Describe what you found, how to reproduce it, and what it could let someone do.

I'll acknowledge a report within a few days, keep you updated while I work on a fix, and credit you in the release notes if you'd like.

## Supported versions

plangraph is pre-1.0. Security fixes go into the latest release only.

## Scope notes

- plangraph is designed to run on your own machine. The server listens on `127.0.0.1` by default; binding any other address requires `PLANGRAPH_TOKEN`, and writes stay off without one.
- plangraph hands API keys to Hermes Agent and does not store them. If you find a path where a key is written to disk, a log or the journal, that is a vulnerability: please report it.
- Builder agents run commands from a plan's `accept::` lines. Treat a plan from someone else like a script from someone else.
