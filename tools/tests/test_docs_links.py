"""Relative links and images of every Markdown file in the tree must point to existing files (tools/check_all_links.py)."""
from pathlib import Path

import check_all_links as cl

ROOT = Path(__file__).resolve().parents[2]


def test_no_dead_links_in_the_tree():
    assert cl.main() == 0


def test_checker_finds_dead_links_and_skips_code(tmp_path, monkeypatch):
    (tmp_path / "ok.md").write_text("x")
    (tmp_path / "pic.png").write_bytes(b"x")
    md = tmp_path / "t.md"
    md.write_text(
        "[a](ok.md) [b](ok.md#sec) ![c](pic.png) [web](https://example.org/x) [top](#top)\n"
        "[bad](gone.md) ![bad](img/gone.png) <img src=\"gone2.png\">\n"
        "`[code](nope.md)`\n```\n[fenced](nope2.md)\n```\n"
    )
    monkeypatch.setattr(cl, "ROOT", tmp_path)
    assert [t for _, t in cl.check_file(md)] == ["gone.md", "img/gone.png", "gone2.png"]

