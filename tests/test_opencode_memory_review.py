from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import opencode_memory_review as mod


def test_slug():
    assert mod.slug("New Skill: Jira Intake") == "new-skill-jira-intake"


def test_clip_keeps_marker():
    txt = "a" * 200
    out = mod.clip(txt, 40)
    assert "[... transcript clipped ...]" in out
    assert len(out) > 40


def test_remember_matches_agents_keywords():
    assert mod.remember("Please update AGENTS.md with this workflow")
    assert not mod.remember("What is the weather in Tel Aviv?")


def test_pick_json_handles_code_fence():
    txt = "```json\n{\"insights\": []}\n```"
    assert mod.pick_json(txt) == {"insights": []}


def test_diff_for_new_file():
    out = mod.diff("/tmp/foo/SKILL.md", "", "hello\n")
    assert "/dev/null" in out
    assert "+hello" in out


def test_allowed_paths():
    assert mod.allowed(mod.GLOBAL)
    assert mod.allowed(mod.SKILLS / "demo" / "SKILL.md")
    assert not mod.allowed(Path("/tmp/nope.txt"))


def test_db_path_uses_env(monkeypatch):
    monkeypatch.setenv("OPENCODE_MEMORY_REVIEW_DB", "/tmp/custom-opencode.db")
    assert mod.db_path() == Path("/tmp/custom-opencode.db")


def test_pick_json_extracts_json_body():
    txt = 'prefix {"insights": [{"kind": "global_agents"}]} suffix'
    assert mod.pick_json(txt) == {"insights": [{"kind": "global_agents"}]}


def test_recent_filters_old_sessions(monkeypatch):
    monkeypatch.setattr(mod, "now", lambda: 10 * 60 * 60 * 1000)
    items = [
        mod.Ses("a", "new", "/tmp", 9 * 60 * 60 * 1000 + 30 * 60 * 1000),
        mod.Ses("b", "old", "/tmp", 7 * 60 * 60 * 1000),
    ]
    out = mod.recent(items, 1)
    assert [item.id for item in out] == ["a"]


def test_feedback_focuses_on_new_user_messages():
    items = [
        mod.Msg("m1", "assistant", 1, "I changed the todo list."),
        mod.Msg("m2", "user", 2, "That is not the right task. Keep scope focused."),
        mod.Msg("m3", "assistant", 3, "I fixed the todo list."),
        mod.Msg("m4", "user", 4, "Next time do not replace the active plan."),
    ]
    row = {"last_user_time_created": 2, "last_user_message_id": "m2"}
    out = mod.feedback(items, row)
    assert "I fixed the todo list." in out
    assert "Next time do not replace the active plan." in out
    assert "That is not the right task." not in out


def test_seen_uses_last_user_marker():
    last = mod.Msg("m4", "user", 4, "feedback")
    row = {"last_user_time_created": 4, "last_user_message_id": "m4"}
    assert mod.seen(row, last)


def test_path_strings_collects_tool_paths():
    home = str(Path.home())
    obj = {
        "workdir": f"{home}/Repositories/Orchid-Agent",
        "nested": {"filePath": f"{home}/Repositories/Orchid-Agent/AGENTS.md"},
    }
    out = mod.path_strings(obj)
    assert f"{home}/Repositories/Orchid-Agent" in out
    assert f"{home}/Repositories/Orchid-Agent/AGENTS.md" in out


def test_repo_hint_prefers_recent_tool_path(tmp_path, monkeypatch):
    root = tmp_path / "Repositories"
    repo = root / "Demo"
    repo.mkdir(parents=True)
    (repo / "AGENTS.md").write_text("demo\n", encoding="utf-8")
    monkeypatch.setattr(mod, "REPOS", root)
    monkeypatch.setattr(mod, "HOME", tmp_path)
    ses = mod.Ses("s", "t", str(tmp_path), 0)
    out = mod.repo_hint(ses, [str(repo / "src"), str(repo / "file.py")])
    assert out == repo / "AGENTS.md"


def test_extract_promotes_global_to_repo_when_repo_hint_exists(monkeypatch, tmp_path):
    repo = tmp_path / "Repo"
    repo.mkdir()
    agents = repo / "AGENTS.md"
    agents.write_text("demo\n", encoding="utf-8")

    def fake_run(prompt, title):
        return {
            "insights": [
                {
                    "kind": "global_agents",
                    "title": "Repo-specific note",
                    "why": "why",
                    "instruction": "do the thing",
                }
            ]
        }

    monkeypatch.setattr(mod, "run", fake_run)
    monkeypatch.setattr(mod, "skill_list", lambda: [])
    monkeypatch.setattr(mod, "read", lambda path: "")
    ses = mod.Ses("s", "title", str(tmp_path), 0)
    out = mod.ask_extract(ses, "USER FEEDBACK:\nfix this", agents)
    assert out[0].kind == "repo_agents"
    assert out[0].target_path == str(agents)
