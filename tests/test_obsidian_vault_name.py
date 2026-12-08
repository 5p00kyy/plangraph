"""The plan view carries the plans folder's own name: Obsidian calls a vault by its folder, and the web's
"Open in Obsidian" link used to say vault=vault whatever the folder was called."""
from plangraph import service


def test_plan_view_names_the_plans_folder(tmp_path, monkeypatch):
    vault = tmp_path / "my notes"
    (vault / "Projects").mkdir(parents=True)
    (vault / "Projects" / "Plan.md").write_text("---\ntype: plan\n---\n# Plan\nGoal.\n")
    monkeypatch.setattr(service, "VAULT", vault)
    assert service.view("Projects/Plan.md", overlays=False)["vault"] == "my notes"
