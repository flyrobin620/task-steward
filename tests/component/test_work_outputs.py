"""Which ``work/`` files the Dashboard serves, on a real ledger and file system (UC-DIRECT-010,
DN029, T341)."""

from __future__ import annotations

import os
import posixpath
import re
import subprocess
from pathlib import Path

import pytest

from tests.machine_harness import Harness
from tsw.home import Home
from tsw.host.markdown import render_page
from tsw.host.status_app import NOT_REGISTERED, WORK_GONE, StatusApp, attempt_repos, in_attempt

mark = pytest.mark
PAGE = "work/T001/a1/repo/docs/html/zh-CN/DN015.html"


def link_dir(link: Path, target: Path) -> None:
    """A directory link: a junction on Windows (no privilege needed), else a symlink."""
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True
        )
    else:
        link.symlink_to(target, target_is_directory=True)


def register(h: Harness, task_id: str, output_id: str, ref: str) -> None:
    h.run(
        "output_link",
        task_id=task_id,
        output_id=output_id,
        type="design",
        ref=ref,
        delivery="draft",
        evidence=["test"],
        verified_at="2026-11-23T00:00:00Z",
    )


def write(home: Home, ref: str, text: str = "x") -> Path:
    path = home.root.joinpath(*ref.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def h(home: Home) -> Harness:
    harness = Harness(home)
    harness.register("T001")
    harness.register("T002")
    register(harness, "T001", "O-T001-zh", PAGE)
    register(harness, "T001", "O-T001-en", "work/T001/a1/repo/docs/html/en/DN015.html")
    register(harness, "T001", "O-T001-notes", "work/T001/a1/drafts/notes.md")
    # Another task cannot hand out T001's files, nor its own ones by a crooked path.
    register(harness, "T002", "O-T002-stolen", "work/T001/a1/secret.html")
    register(harness, "T002", "O-T002-crooked", "work/T002/a1/../../T001/a1/secret.html")
    for ref in (
        PAGE,
        "work/T001/a1/repo/docs/html/en/DN015.html",
        "work/T001/a1/repo/docs/html/zh-CN/style.css",
        "work/T001/a1/repo/docs/html/zh-CN/img/figure.svg",
        "work/T001/a1/repo/docs/html/zh-CN/img/LOGO.PNG",
        "work/T001/a1/repo/docs/html/zh-CN/DN014.html",
        "work/T001/a1/repo/docs/html/zh-CN/app.js",
        "work/T001/a1/repo/docs/html/zh-CN/data.json",
        "work/T001/a1/repo/docs/html/shared.css",
        "work/T001/a1/repo/.env",
        "work/T001/a1/secret.html",
        "work/T001/a1/drafts/notes.md",
    ):
        write(home, ref)
    return harness


@mark.use_case("UC-DIRECT-010")
def test_only_registered_outputs_and_their_page_resources_are_served(h: Harness) -> None:
    app = StatusApp(h.home)
    root = h.home.root.resolve()
    for ref in (
        PAGE,
        "work/T001/a1/repo/docs/html/en/DN015.html",
        "work/T001/a1/drafts/notes.md",
        "work/T001/a1/repo/docs/html/zh-CN/style.css",
        "work/T001/a1/repo/docs/html/zh-CN/img/figure.svg",  # a subdirectory
        "work/T001/a1/repo/docs/html/zh-CN/img/LOGO.PNG",  # the extension in any case
    ):
        found, why = app.work_file(ref)
        assert (found, why) == (root.joinpath(*ref.split("/")), ""), ref
    for ref in (
        "work/T001/a1/repo/docs/html/zh-CN/DN014.html",  # a page beside it, not registered
        "work/T001/a1/repo/docs/html/zh-CN/app.js",  # not a style, image or font
        "work/T001/a1/repo/docs/html/zh-CN/data.json",
        "work/T001/a1/repo/docs/html/shared.css",  # above the output's directory
        "work/T001/a1/repo/.env",
        "work/T001/a1/secret.html",  # registered only by another task
        "work/T002/a1/../../T001/a1/secret.html",
        "work/T001/a1/repo/docs/html/zh-CN/../../html/zh-CN/DN015.html",
        "work/T001/a1/repo/docs/html/zh-CN/",
        "work/T001/a1/repo/docs/html/zh-CN",
        "work/T001/a1/drafts/notes.md:stream",
        "work/T001/a1/repo\\docs\\html\\zh-CN\\style.css",
        "runs/T001/a1/brief.md",
    ):
        assert app.work_file(ref) == (None, NOT_REGISTERED), ref
    # Registered, but the work directory was cleaned up.
    h.home.root.joinpath(*PAGE.split("/")).unlink()
    assert app.work_file(PAGE) == (None, WORK_GONE)
    assert app.work_file("work/T001/a1/repo/docs/html/zh-CN/style.css")[1] == ""


@mark.use_case("UC-DIRECT-010")
def test_a_link_or_junction_out_of_range_is_refused(h: Harness, tmp_path: Path) -> None:
    app = StatusApp(h.home)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.css").write_text("secret", encoding="utf-8")
    (outside / "leak.html").write_text("secret", encoding="utf-8")
    # A directory link inside the output's directory, pointing outside the data directory.
    link_dir(h.home.root / "work/T001/a1/repo/docs/html/zh-CN/assets", outside)
    assert app.work_file("work/T001/a1/repo/docs/html/zh-CN/assets/leak.css") == (
        None,
        NOT_REGISTERED,
    )
    # A registered output reached through a link to outside its task's work directory.
    link_dir(h.home.root / "work/T001/a1/linked", outside)
    register(h, "T001", "O-T001-linked", "work/T001/a1/linked/leak.html")
    assert app.work_file("work/T001/a1/linked/leak.html") == (None, NOT_REGISTERED)
    # A link to another task's work directory is out of range too.
    write(h.home, "work/T002/a1/other.css")
    link_dir(h.home.root / "work/T001/a1/repo/docs/html/zh-CN/t2", h.home.root / "work/T002/a1")
    assert app.work_file("work/T001/a1/repo/docs/html/zh-CN/t2/other.css") == (
        None,
        NOT_REGISTERED,
    )
    # A link that stays inside the output's directory is followed.
    link_dir(
        h.home.root / "work/T001/a1/repo/docs/html/zh-CN/pics",
        h.home.root / "work/T001/a1/repo/docs/html/zh-CN/img",
    )
    found, why = app.work_file("work/T001/a1/repo/docs/html/zh-CN/pics/figure.svg")
    assert why == "" and found is not None and found.name == "figure.svg"


@mark.use_case("UC-DIRECT-010")
def test_a_file_symlink_out_of_range_is_refused(h: Harness, tmp_path: Path) -> None:
    secret = tmp_path / "id_rsa.png"
    secret.write_text("secret", encoding="utf-8")
    page = h.home.root.joinpath(*PAGE.split("/"))
    page.unlink()
    try:
        (page.parent / "leak.png").symlink_to(secret)
        page.symlink_to(secret)
    except OSError as exc:  # pragma: no cover - Windows without the symlink privilege
        pytest.skip(f"cannot create a symbolic link here: {exc}")
    app = StatusApp(h.home)
    assert app.work_file("work/T001/a1/repo/docs/html/zh-CN/leak.png") == (None, NOT_REGISTERED)
    assert app.work_file(PAGE) == (None, NOT_REGISTERED)


@mark.use_case("UC-DIRECT-010")
def test_a_resource_link_must_lead_to_a_resource(h: Harness) -> None:
    folder = h.home.root.joinpath(*PAGE.split("/")).parent
    try:
        (folder / "style2.css").symlink_to(folder / "DN014.html")
        (folder / "secret.png").symlink_to(h.home.root / "work/T001/a1/repo/.env")
        (folder / "alias.png").symlink_to(folder / "img" / "LOGO.PNG")
    except OSError as exc:  # pragma: no cover - Windows without the symlink privilege
        pytest.skip(f"cannot create a symbolic link here: {exc}")
    app = StatusApp(h.home)
    base = PAGE.rsplit("/", 1)[0]
    assert app.work_file(f"{base}/style2.css") == (None, NOT_REGISTERED)
    assert app.work_file(f"{base}/secret.png") == (None, NOT_REGISTERED)
    found, why = app.work_file(f"{base}/alias.png")
    assert why == "" and found is not None and found.name == "LOGO.PNG"


@mark.use_case("UC-DIRECT-014")
def test_the_images_a_markdown_page_shows_are_served_beside_it(h: Harness) -> None:
    """The Markdown page (DN022 §10, T368) shows a relative image at the address the browser
    resolves against the .md file: an image beside a registered output is one of its resources."""
    notes = write(h.home, "work/T001/a1/drafts/notes.md", "# 笔记\n\n![图](img/pic.png)\n")
    write(h.home, "work/T001/a1/drafts/img/pic.png")
    page = render_page(notes.read_text(encoding="utf-8"), notes.name)
    found = re.search(r'<img class="md-img" src="([^"]+)"', page)
    assert found is not None, page
    asked = posixpath.normpath(posixpath.join("work/T001/a1/drafts", found.group(1)))
    served, why = StatusApp(h.home).work_file(asked)
    assert why == "" and served is not None and served.name == "pic.png"
    # An image outside the output's directory is not handed out by a page that names it.
    write(h.home, "work/T001/a1/elsewhere.png")
    assert StatusApp(h.home).work_file("work/T001/a1/elsewhere.png") == (None, NOT_REGISTERED)


@pytest.fixture
def attempt(h: Harness) -> Path:
    """T003's attempt a1 (repository ``demo``), with pages, resources and other files in its
    work directory (DN029, T409)."""
    h.register("T003")
    h.plan("T003")
    h.dispatch("T003")
    for ref in (
        "result.md",
        "report.html",
        "RESULT2.MD",
        "style.css",
        "img/fig.png",
        "fonts/a.woff2",
        "data.json",
        "run.log",
        "notes.txt",
        "page.js",
        ".hidden.md",
        ".cache/x.png",
        "sub/page.md",
        "demo/README.md",
        "demo/docs/x.png",
        "other-wt/.git",
        "other-wt/a.png",
        "img/nested-wt/.git",
        "img/nested-wt/b.png",
    ):
        write(h.home, f"work/T003/a1/{ref}")
    return h.home.root / "work" / "T003" / "a1"


@mark.use_case("UC-DIRECT-010")
def test_pages_directly_in_an_attempt_directory_are_served_unregistered(
    h: Harness, attempt: Path
) -> None:
    app = StatusApp(h.home)
    for name in ("result.md", "report.html", "RESULT2.MD", "style.css", "img/fig.png"):
        found, why = app.work_file(f"work/T003/a1/{name}")
        assert (found, why) == (attempt.resolve().joinpath(*name.split("/")), ""), name
    assert app.work_file("work/T003/a1/fonts/a.woff2")[1] == ""
    for name in (
        "data.json",  # not a page: other types still need registering
        "run.log",
        "notes.txt",
        "page.js",
        ".hidden.md",  # dot paths
        ".cache/x.png",
        "sub/page.md",  # a page in a subdirectory
        "demo/README.md",  # the task's repository worktree
        "demo/docs/x.png",
        "DEMO/docs/x.png",  # the repository's name in any case
        "other-wt/a.png",  # a git working tree the ledger does not name
        "img/nested-wt/b.png",
        "fonts",  # a directory
    ):
        assert app.work_file(f"work/T003/a1/{name}") == (None, NOT_REGISTERED), name
    # Only an attempt the ledger has: not another directory of the task, nor the task's own.
    write(h.home, "work/T003/a9/result.md")
    write(h.home, "work/T003/result.md")
    assert app.work_file("work/T003/a9/result.md") == (None, NOT_REGISTERED)
    assert app.work_file("work/T003/result.md") == (None, NOT_REGISTERED)
    # Cleaned up: the page is gone.
    assert app.work_file("work/T003/a1/missing.md") == (None, WORK_GONE)
    # Registering still serves a file in the repository, as before.
    register(h, "T003", "O-T003-readme", "work/T003/a1/demo/README.md")
    assert app.work_file("work/T003/a1/demo/README.md")[1] == ""


@mark.use_case("UC-DIRECT-010")
def test_unregistered_files_are_checked_at_their_real_path(
    h: Harness, attempt: Path, tmp_path: Path
) -> None:
    app = StatusApp(h.home)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.png").write_text("secret", encoding="utf-8")
    # A junction out of the attempt directory, into the repository, or into a dot directory.
    link_dir(attempt / "linked", outside)
    link_dir(attempt / "pics", attempt / "demo" / "docs")
    link_dir(attempt / "cached", attempt / ".cache")
    link_dir(attempt / "art", attempt / "img")
    assert app.work_file("work/T003/a1/linked/leak.png") == (None, NOT_REGISTERED)
    assert app.work_file("work/T003/a1/pics/x.png") == (None, NOT_REGISTERED)
    assert app.work_file("work/T003/a1/cached/x.png") == (None, NOT_REGISTERED)
    # A junction that stays in the attempt directory, out of repositories, is followed.
    found, why = app.work_file("work/T003/a1/art/fig.png")
    assert why == "" and found is not None and found.name == "fig.png"
    # The attempt directory itself a git working tree: nothing unregistered from it.
    write(h.home, "work/T003/a1/.git")
    assert app.work_file("work/T003/a1/result.md") == (None, NOT_REGISTERED)
    assert app.work_file("work/T003/a1/img/fig.png") == (None, NOT_REGISTERED)


@mark.use_case("UC-DIRECT-010")
def test_an_attempt_directory_that_is_a_link_out_of_its_task_serves_nothing(
    h: Harness, attempt: Path, tmp_path: Path
) -> None:
    """PR #135 review: the task's work directory bounds unregistered files too."""
    h.register("T005")
    h.plan("T005")
    h.dispatch("T005")
    own = h.home.root / "work" / "T005" / "a1"
    if own.exists():
        own.rmdir()
    own.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "result.md").write_text("secret", encoding="utf-8")
    link_dir(own, outside)
    app = StatusApp(h.home)
    assert app.work_file("work/T005/a1/result.md") == (None, NOT_REGISTERED)
    # Nor into another task's attempt directory.
    if os.name == "nt":
        own.rmdir()  # removes the junction, not its target
    else:
        own.unlink()
    link_dir(own, attempt)
    assert app.work_file("work/T005/a1/result.md") == (None, NOT_REGISTERED)
    assert app.work_file("work/T003/a1/result.md")[1] == ""


@mark.use_case("UC-DIRECT-010")
def test_an_unregistered_page_link_must_lead_to_a_page_directly_in_the_attempt(
    h: Harness, attempt: Path, tmp_path: Path
) -> None:
    secret = tmp_path / "secret.md"
    secret.write_text("secret", encoding="utf-8")
    try:
        (attempt / "leak.md").symlink_to(secret)
        (attempt / "deep.md").symlink_to(attempt / "sub" / "page.md")
        (attempt / "repo.md").symlink_to(attempt / "demo" / "README.md")
        (attempt / "data.md").symlink_to(attempt / "data.json")
        (attempt / "same.md").symlink_to(attempt / "result.md")
        (attempt / "picture.md").symlink_to(attempt / "img" / "fig.png")  # a page name, an image
        (attempt / "img" / "page.png").symlink_to(attempt / "result.md")  # an image name, a page
    except OSError as exc:  # pragma: no cover - Windows without the symlink privilege
        pytest.skip(f"cannot create a symbolic link here: {exc}")
    app = StatusApp(h.home)
    for name in ("leak.md", "deep.md", "repo.md", "data.md", "picture.md", "img/page.png"):
        assert app.work_file(f"work/T003/a1/{name}") == (None, NOT_REGISTERED), name
    found, why = app.work_file("work/T003/a1/same.md")
    assert why == "" and found is not None and found.name == "result.md"


@mark.use_case("UC-DIRECT-010")
def test_the_repositories_of_an_attempt_include_its_extra_ones(h: Harness) -> None:
    """The worktrees of extra repositories (DN039 §1) are excluded like the primary one."""
    repos = frozenset({"demo", "docs-site"})
    assert in_attempt(["result.md"], repos) == "page"
    assert in_attempt(["style.css"], repos) == "resource"
    assert in_attempt(["img", "a.png"], repos) == "resource"
    for rest in (["docs-site", "a.png"], ["Docs-Site", "a.png"], ["sub", "page.md"], []):
        assert in_attempt(rest, repos) is None, rest
    h.register("T004")
    h.plan("T004")
    h.dispatch("T004")
    with h.ledger.view() as conn:
        conn_repos = attempt_repos(conn, ["work", "T004", "a1", "x.md"])
        assert conn_repos == frozenset({"demo"})
        assert attempt_repos(conn, ["work", "T004", "a2", "x.md"]) is None
        assert attempt_repos(conn, ["work", "T004", "a1"]) is None
