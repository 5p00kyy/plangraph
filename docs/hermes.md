# Hermes and what needs it

plangraph runs without [Hermes Agent](https://hermes-agent.nousresearch.com). Planning, `check`, `next`, `show`, `brief`, the web view and the MCP planning tools need nothing but Python and what comes with plangraph (`see` also needs Node and Playwright). Overlays that read Hermes Kanban show nothing when it isn't there.

These need the `hermes` command on your PATH, and say so in one line when it is missing (CLI `ERROR: ...`, MCP tool reply, HTTP 503, and a note beside the Send buttons in the web view):

- `plangraph dispatch` and the web Send / Start / Retry buttons: they create and release Kanban cards (`hermes kanban`).
- The factory (`tick`, autopilot, send back, review and rework cards).
- The chat agent, only if you set `command` in `agent.yaml` to `hermes -p planner chat` (the planner profile has your model provider; the default profile may not). The chat is off until that file exists; see [Talk to an agent inside plangraph](../README.md#talk-to-an-agent-inside-plangraph). Point it at another CLI agent and it doesn't need Hermes.

## Setting it up

Install Hermes Agent once (Linux, macOS, WSL2):

    curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash

Then open **Settings > Agent and models** in the UI and choose **Add a model provider**: a local OpenAI-compatible server (llama.cpp, vLLM, Ollama, LM Studio: name, address, model) or a hosted provider's API key. **Test** asks the server for its models; **Review** shows exactly what will change before anything does. plangraph hands the key to Hermes and never stores it. The same from a terminal:

    plangraph hermes setup --preset local --base-url http://localhost:8080/v1 --model my-model --apply
    plangraph hermes setup --preset cheap-api --apply     # small fast builder, mid-priced reviewer; needs a hosted provider key in Hermes

Without `--apply` it prints what it would do and changes nothing. `plangraph hermes doctor` says in plain words what is missing before a plan can run.

Two things are left to you, because they are global Hermes settings that plangraph does not edit: install and start the gateway (`hermes gateway install`, which also starts it; on a fresh Hermes `hermes gateway start` fails with "Gateway service is not installed". Without a gateway, tasks sit in `ready`; on Linux run it from a real login, not `su -` or `sudo -u`, because the systemd user service needs a session bus) and turn off Kanban auto-decompose (`hermes config set kanban.auto_decompose false`, so Hermes does not re-split tasks the plan already broke down). The doctor flags both, and a missing git `user.name`/`user.email` (builders commit), with these exact commands. `plangraph serve` runs the factory loop itself, so finished tasks land without `plangraph factory run` (turn it off in Settings > Advanced). The Hermes installer takes several minutes and a few GB.

## Profiles and personas

`plangraph hermes setup` makes three Hermes profiles: `builder`, `reviewer` and `planner`. Besides their model, skills and (for the builder) the gate plugin, it gives each a short role persona in `~/.hermes/profiles/<name>/SOUL.md`: how to work, what to refuse, and a pointer to the plangraph skill that has the card mechanics. A fresh Hermes profile has only Hermes's generic persona, which setup replaces.

To customise one, edit `~/.hermes/profiles/<name>/SOUL.md` by hand; Hermes reads it again on the next message. plangraph never overwrites a SOUL.md you changed: setup writes one only when it is missing or is still Hermes's own default text, and a re-run changes nothing. When a later plangraph ships a newer persona, setup says "update available" and leaves your file as it is. What setup wrote is recorded in `.plangraph-soul.json` in the profile folder (role, version, sha256) so plangraph can tell its own text from yours; delete that file and SOUL.md if you want the shipped persona back, then run setup again.

`plangraph hermes doctor` warns (`soul-builder`, `soul-reviewer`, `soul-planner`) when a profile still has Hermes's generic persona, and shows the setup command. It is a warning, not a blocker. Keep rules that only apply to your own repositories in the repository's `AGENTS.md`, not in the SOUL.

## Already using Hermes?

If you already have Hermes profiles called `builder`, `reviewer` or `planner` that you set up yourself, setup would add plangraph's gate plugin and skills to them. A dry run says so (`builder already exists and looks like your own profile; plangraph will add its gate plugin and skills to it`), and Getting started suggests names that leave yours alone. To keep your profiles as they are, give plangraph its own:

    plangraph hermes setup --preset local --builder plangraph-builder --reviewer plangraph-reviewer --planner plangraph-planner --apply
    plangraph config set roles.builder plangraph-builder      # and roles.reviewer, roles.planner

Use `--builder`, `--reviewer` and `--planner` for whichever of the three you want renamed; the others keep their default names. Setup never overwrites a SOUL.md you edited, and it sets only the keys it needs in an existing profile's `config.yaml` with `hermes -p <name> config set`, so your comments stay. If it cannot do that it rewrites the file as plain YAML, says so in the dry run, and leaves a `config.yaml.bak-plangraph-<date>-<time>` copy you can delete once you have looked.

## A card is stuck

First look at the task in the web view (the needs-you list says why it stopped) or `plangraph hermes doctor <plan>`. The common causes are a gate veto that needs a plan edit (for example the plan has no `test:` line, see [docs/plan-format.md](plan-format.md#tests-and-the-gate)), a builder that blocked with a question, and a gateway that is not running.

- **Blocked:** fix what the card says (edit the plan), then Start / Retry in the web view or `plangraph dispatch <plan> --board <board> --node <id> --go --release`.
- **In `triage`:** Hermes moves a card there when the same block repeats twice (`block_loop_detected`). `hermes kanban unblock` and `promote` both refuse a triage card, and Start / Retry only act on blocked ones. Two ways out:
  1. **Archive it and send it again (use this one).** The builder reuses its worktree, so nothing is lost:

         hermes kanban --board <board> archive <card-id>
         # delete the task's `card::` line from the plan
         plangraph dispatch <plan> --board <board> --assignee builder --node <id> --go --release

  2. **`hermes -p builder kanban --board <board> specify <card-id>`** moves it back to todo (the dispatcher then makes it ready). It asks the model to rewrite the card's title and body, so the brief plangraph wrote is replaced with the model's version. Use it only if you do not mind that. Run it with the builder profile (`-p builder`): the default profile may have no model and fails with `AuxiliaryClientUnavailable`.

## Updating

From your clone, check out the newest release (listed on the [releases page](https://github.com/5p00kyy/plangraph/releases)) and reinstall:

    cd ~/src/plangraph && git fetch --tags && git checkout v0.2.0 && pipx install --force .

Then run setup again with the preset you used before:

    plangraph hermes setup --preset <same preset> --apply

It is safe to repeat. The skills are links into the installed package, so they carry new text at once, but the gate plugin is a **copy** in the builder profile, and a link breaks when the Python version changes or plangraph moves. Re-running setup refreshes the gate, re-links the skills and rewrites `PLANGRAPH_GATE_PYTHON` when it points at something that is gone. `plangraph hermes doctor` warns when the gate is older than the installed plangraph, when a skill link points nowhere and when `PLANGRAPH_GATE_PYTHON` names a missing file, each with this command. On a second machine run setup there too: the links and paths are absolute.

## Removing

In each profile setup made (`~/.hermes/profiles/builder`, `reviewer`, `planner`): delete `skills/plangraph` and, in the builder, `plugins/plangraph-gate`, its entry under `plugins: enabled:` in `config.yaml`, and the `PLANGRAPH_GATE_PYTHON` line in `.env`. Delete the profiles themselves (`hermes profile delete <name>`) if you made them only for plangraph; delete `SOUL.md` and `.plangraph-soul.json` if you keep a profile but want Hermes's own persona back. Then `pipx uninstall plangraph`. Your plans folder is left alone. The gate ignores cards that are not plangraph cards, so leftovers do no harm.

## Customising a skill

The skills in `~/.hermes/profiles/<name>/skills/plangraph/` are links into the installed package. Editing through a link changes all three profiles at once and is lost on the next upgrade. To keep your own version, replace the link with a copy:

    cd ~/.hermes/profiles/builder/skills/plangraph
    rm plangraph-worker && cp -r "$(python3 -c 'import plangraph,pathlib;print(pathlib.Path(plangraph.__file__).parent/"hermes_assets/skills/plangraph-worker")')" .

Setup leaves a real folder in place of the link, so your copy stays, and it no longer updates: after an upgrade, compare it with the shipped text yourself.

