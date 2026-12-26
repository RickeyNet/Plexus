"""tools/check_rules.py: each repo rule on small samples, and the repo itself clean.

No database: runs DB-free with ``pytest --noconftest tests/test_check_rules.py``.
"""

from __future__ import annotations

import importlib.util
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_rules", REPO_ROOT / "tools" / "check_rules.py")
assert _spec is not None and _spec.loader is not None
check_rules = importlib.util.module_from_spec(_spec)
sys.modules["check_rules"] = check_rules
_spec.loader.exec_module(check_rules)


def _src(code: str) -> str:
    return textwrap.dedent(code).lstrip()


def _rules(hits) -> list[tuple[int, str]]:
    return [(hit.line, hit.rule) for hit in hits]


# ── exc-in-response ──────────────────────────────────────────────────────────


def _exc(code: str):
    return check_rules.check_exc_in_response("sample.py", _src(code))


def test_exc_broad_catch_into_http_exception():
    hits = _exc(
        """
        async def handler():
            try:
                work()
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))
        """
    )
    assert _rules(hits) == [(5, "exc-in-response")]


def test_exc_every_text_form_and_bare_and_tuple():
    for render in ('f"failed: {e}"', "repr(e)", '"failed: %s" % e', '"failed: {}".format(e)', "str(e)[:200]"):
        for caught in ("Exception as e", "BaseException as e", "(OSError, Exception) as e"):
            hits = _exc(
                f"""
                def handler():
                    try:
                        work()
                    except {caught}:
                        raise HTTPException(500, {render})
                """
            )
            assert _rules(hits) == [(5, "exc-in-response")], (render, caught)


def test_exc_alias_and_response_class():
    hits = _exc(
        """
        def handler():
            try:
                work()
            except Exception as exc:
                message = f"boom {exc}"
                return JSONResponse({"error": message}, status_code=500)
        """
    )
    assert _rules(hits) == [(6, "exc-in-response")]


def test_exc_narrow_catch_is_fine():
    hits = _exc(
        """
        def handler():
            try:
                parse()
            except ValueError as e:
                raise HTTPException(400, detail=str(e))
        """
    )
    assert hits == []


def test_exc_generic_message_is_fine():
    hits = _exc(
        """
        def handler():
            try:
                work()
            except Exception as e:
                LOGGER.error("work failed: %s", e)
                raise HTTPException(500, detail="Work failed")
        """
    )
    assert hits == []


def test_exc_returned_dict_only_in_route_handlers():
    route = _exc(
        """
        @router.get("/api/sample")
        async def sample():
            try:
                work()
            except Exception as e:
                return {"error": str(e)}
        """
    )
    assert _rules(route) == [(6, "exc-in-response")]
    helper = _exc(
        """
        @router.post("/api/sample")
        async def sample():
            async def one(host):
                try:
                    work(host)
                except Exception as e:
                    return {"host": host, "error": str(e)}
            return [await one(h) for h in hosts]
        """
    )
    assert helper == []


def test_pragma_allows_with_reason_only():
    lines = _src(
        """
        x = 1
        # rules: allow exc-in-response -- arithmetic on the request only
        raise HTTPException(400, str(e))
        # rules: allow exc-in-response
        raise HTTPException(400, str(e))
        """
    ).splitlines()
    assert check_rules.allowed(lines, 3, "exc-in-response")
    assert not check_rules.allowed(lines, 3, "ws-accept-before-auth")
    assert not check_rules.allowed(lines, 5, "exc-in-response")


# ── device-link ──────────────────────────────────────────────────────────────


def test_device_link_hand_built_paths_are_reported():
    path = "netcontrol/static/frontend/src/pages/Sample.tsx"
    code = _src(
        """
        <Link to={`/devices/${h.id}`}>{h.hostname}</Link>
        navigate('/devices/' + id);
        apiRequest(`/lab/devices/${deviceId}`);
        <DeviceLink hostId={h.id} name={h.hostname} />
        """
    )
    assert _rules(check_rules.check_device_link(path, code)) == [(1, "device-link"), (2, "device-link")]


def test_device_link_helper_and_ts_pragma_are_allowed():
    code = "return `/devices/${id}`;"
    assert check_rules.check_device_link(check_rules.DEVICE_PATH_TS, code) == []
    lines = ["// rules: allow device-link -- an API path, not the page", code]
    assert check_rules.allowed(lines, 2, "device-link")


# ── ws-accept-before-auth ────────────────────────────────────────────────────


def _ws(code: str):
    return check_rules.check_ws_accept("sample.py", _src(code))


def test_ws_accept_after_session_check_is_fine():
    hits = _ws(
        """
        @ws_router.websocket("/ws/sample/{job_id}")
        async def sample(websocket: WebSocket, job_id: int):
            session = await verify_ws_session(websocket.cookies.get("session"), websocket)
            if not session:
                await websocket.close(code=1008)
                return
            await websocket.accept()
        """
    )
    assert hits == []


def test_ws_accept_before_session_check():
    hits = _ws(
        """
        @ws_router.websocket("/ws/sample")
        async def sample(websocket: WebSocket):
            await websocket.accept()
            session = await verify_ws_session(websocket.cookies.get("session"), websocket)
        """
    )
    assert _rules(hits) == [(3, "ws-accept-before-auth")]


def test_ws_accept_without_session_check():
    hits = _ws(
        """
        @ws_router.websocket("/ws/sample")
        async def sample(ws: WebSocket):
            await ws.accept()
        """
    )
    assert _rules(hits) == [(3, "ws-accept-before-auth")]


def test_ws_ignores_http_routes():
    hits = _ws(
        """
        @router.post("/api/sample")
        async def sample(invite):
            await invite.accept()
        """
    )
    assert hits == []


# ── migrations ───────────────────────────────────────────────────────────────

SCHEMA = """
CREATE TABLE IF NOT EXISTS widgets (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT NOT NULL DEFAULT '',  -- a comment, with a comma
    color   TEXT,
    size    NUMERIC(10, 2),
    UNIQUE (name)
);
"""


def _migrations(*files: tuple[str, str]):
    sources = {f"routes/migrations/{name}": _src(code) for name, code in files}
    return check_rules.check_migrations(sources, SCHEMA, legacy=range(0))


def test_schema_columns_parse():
    assert check_rules.schema_columns(SCHEMA) == {"widgets": {"id", "name", "color", "size"}}


def test_migration_literal_column_in_schema_is_fine():
    hits = _migrations(
        (
            "0200_color.py",
            'async def up(db):\n    await db.execute("ALTER TABLE widgets ADD COLUMN IF NOT EXISTS color TEXT")\n',
        )
    )
    assert hits == []


def test_migration_column_missing_from_schema():
    hits = _migrations(
        (
            "0200_weight.py",
            'async def up(db):\n    await db.execute("ALTER TABLE widgets ADD COLUMN IF NOT EXISTS weight REAL")\n',
        )
    )
    assert _rules(hits) == [(2, "migration-column-in-schema")]
    assert "widgets.weight" in hits[0].message


def test_migration_fstring_loop_over_constant_is_resolved():
    code = """
        _COLUMNS = (("color", "TEXT"), ("weight", "REAL"))
        _TABLE = "widgets"


        async def up(db):
            for name, decl in _COLUMNS:
                await db.execute(f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS {name} {decl}")
        """
    hits = _migrations(("0201_loop.py", code))
    assert [hit.message.split()[0] for hit in hits] == ["widgets.weight"]


def test_migration_unresolvable_fstring_is_reported():
    code = """
        async def up(db, columns):
            for name in columns:
                await db.execute(f"ALTER TABLE widgets ADD COLUMN {name} TEXT")
        """
    hits = _migrations(("0202_dynamic.py", code))
    assert _rules(hits) == [(3, "migration-column-in-schema")]
    assert "cannot resolve" in hits[0].message


def test_migration_column_later_dropped_or_renamed_is_skipped():
    hits = _migrations(
        (
            "0203_add.py",
            'SQL = "ALTER TABLE widgets ADD COLUMN shade TEXT; ALTER TABLE widgets ADD COLUMN tint TEXT"\n',
        ),
        ("0204_drop.py", 'SQL = "ALTER TABLE widgets DROP COLUMN IF EXISTS shade"\n'),
        ("0205_rename.py", 'SQL = "ALTER TABLE widgets RENAME COLUMN tint TO color"\n'),
    )
    assert hits == []


def test_migration_legacy_range_is_skipped():
    sources = {"routes/migrations/0050_old.py": 'SQL = "ALTER TABLE widgets ADD COLUMN weight REAL"\n'}
    assert check_rules.check_migrations(sources, SCHEMA, legacy=range(33, 177)) == []


def test_migration_numbers_unique():
    hits = _migrations(("0300_a.py", "X = 1\n"), ("0300_b.py", "X = 2\n"))
    assert _rules(hits) == [(1, "migration-number-unique")]


# ── docs: doc-name, doc-size ─────────────────────────────────────────────────

_FILES = [
    "AGENTS.md",
    "agent-index/README.md",
    "agent-index/backend/widgets.md",
    "agent-index/generated/api-routes/widgets.md",
    "netcontrol/widgets.py",
    "netcontrol/routes/widgets.py",
    "netcontrol/static/frontend/src/api/widgets.ts",
    "netcontrol/static/frontend/src/pages/Widgets/Widgets.tsx",
    "routes/migrations/0001_widgets.py",
    "tests/test_widgets.py",
]
_KNOWN = check_rules.Known(
    paths=frozenset({"/".join(p.split("/")[:i]) for p in _FILES for i in range(1, p.count("/") + 2)}),
    names=frozenset({"WidgetPanel", "useWidgets", "list_widgets", "_can_modify", "widgets", "run"}),
    basenames=frozenset(p.rsplit("/", 1)[-1] for p in _FILES),
    ignored=lambda path: path.startswith(".venv/") or path.endswith(".crt"),
)


def _doc(text: str, path: str = "agent-index/backend/widgets.md"):
    return check_rules.check_doc_names(path, _src(text), _KNOWN)


def _bad(text: str, path: str = "agent-index/backend/widgets.md") -> list[str]:
    return [hit.message.split("`")[1] for hit in _doc(text, path)]


def test_backtick_tokens_skip_fences_and_comments_and_mark_struck():
    tokens = check_rules.backtick_tokens(
        _src(
            """
            Use `alpha` and ~~`beta`~~.
            ```bash
            `gamma`
            ```
            <!-- `delta` -->
            ``code with ` tick``
            """
        )
    )
    assert [(t.line, t.text, t.struck) for t in tokens] == [
        (1, "alpha", False),
        (1, "beta", True),
        (6, "code with ` tick", False),
    ]


def test_doc_name_existing_paths_pass():
    assert (
        _bad(
            """
        `netcontrol/routes/widgets.py`, `netcontrol/routes/`, `tests/test_widgets.py::test_list`,
        `netcontrol/widgets.py:12`, `../README.md` (the doc's folder), `src/api/widgets.ts` (frontend),
        `routes/migrations/<NNNN>_*.py`, `src/pages/<Page>/<Page>.tsx`, `netcontrol/*.py`
        """
        )
        == []
    )


def test_doc_name_missing_paths_are_reported():
    assert _bad(
        """
        `netcontrol/routes/gadgets.py` and `agent-index/generated/api-routes.md` and `routes/widgets.py`
        and `netcontrol/routes/*.tsx`
        """
    ) == [
        "netcontrol/routes/gadgets.py",
        "agent-index/generated/api-routes.md",
        "routes/widgets.py",
        "netcontrol/routes/*.tsx",
    ]


def test_doc_name_not_repo_paths_are_skipped():
    assert (
        _bad(
            """
        `/api/widgets`, `https://example.com/widgets`, `owner/repo`, `read/write`, `.venv/Scripts/ruff.exe`,
        `netcontrol/build/*.crt`, `python tools/gadgets.py --check`, `<a>/<b>`
        """
        )
        == []
    )


def test_doc_name_module_and_attribute():
    assert _bad("`netcontrol/widgets.list_widgets` and `netcontrol/widgets.list_gadgets`") == [
        "netcontrol/widgets.list_gadgets"
    ]
    assert _bad("`routes/widgets.list_widgets`") == ["routes/widgets.list_widgets"]


def test_doc_name_bare_file_names():
    assert _bad("`widgets.py`, `Widgets.tsx`, `gadgets.py`, `state.json`, `.ts`, `.env`") == ["gadgets.py"]


def test_doc_name_code_names():
    assert _bad(
        """
        Known: `WidgetPanel`, `useWidgets`, `list_widgets()`, `_can_modify`, `widgets.list_widgets`, `run()`.
        Unknown: `GadgetPanel`, `useGadgets`, `list_gadgets()`, `_can_delete`, `widgets.list_gadgets`.
        Skipped: `config_backups`, `PLEXUS_TEST_PG_URL`, `--check`, `$HOME`, `useX`, `use<Thing>`,
        `vX.Y.Z`, `key=value`, `GET /api/widgets`.
        """
    ) == ["GadgetPanel", "useGadgets", "list_gadgets()", "_can_delete", "widgets.list_gadgets"]


def test_doc_name_struck_and_fenced_names_are_skipped():
    assert _bad("Gone: ~~`GadgetPanel`~~.\n```\n`GadgetPanel`\n```\n") == []


def test_doc_name_markdown_pragma():
    lines = _src(
        """
        <!-- rules: allow doc-name -- an external library's class -->
        Raises `UpstreamError`.
        Raises `OtherError`. <!-- rules: allow doc-name -- an external class -->

        Raises `ThirdError`. <!-- rules: allow doc-name -->
        """
    ).splitlines()
    assert check_rules.allowed(lines, 2, "doc-name")
    assert check_rules.allowed(lines, 3, "doc-name")
    assert not check_rules.allowed(lines, 5, "doc-name")  # no reason given
    assert not check_rules.allowed(lines, 3, "doc-size")


def test_doc_files_selection():
    paths = [
        "AGENTS.md",
        "CLAUDE.md",
        "README.md",
        "routes/db/CLAUDE.md",
        "agent-index/README.md",
        "agent-index/backend/widgets.md",
        "agent-index/generated/api-routes/widgets.md",
        ".claude/skills/add-widget/SKILL.md",
        ".claude/skills/add-widget/notes.md",
        "docs/widgets.md",
    ]
    assert check_rules.doc_files(paths) == [
        ".claude/skills/add-widget/SKILL.md",
        "AGENTS.md",
        "CLAUDE.md",
        "agent-index/README.md",
        "agent-index/backend/widgets.md",
        "routes/db/CLAUDE.md",
    ]


def test_token_targets_for_changed_files():
    doc = "agent-index/backend/widgets.md"
    assert check_rules.token_targets(doc, "netcontrol/routes/widgets.py") == [
        "netcontrol/routes/widgets.py",
        "agent-index/backend/netcontrol/routes/widgets.py",
        "netcontrol/static/frontend/netcontrol/routes/widgets.py",
    ]
    assert "agent-index/README.md" in check_rules.token_targets(doc, "../README.md")
    assert check_rules.token_targets(doc, "widgets.py") == ["*/widgets.py", "widgets.py"]
    # A glob or placeholder names a kind of file, not a changed one.
    assert check_rules.token_targets(doc, "netcontrol/*.py") == []
    assert check_rules.token_targets(doc, "src/pages/<Page>/<Page>.tsx") == []


def _size(path: str, size: int, newline: str = "\n"):
    line = "x" * 9 + newline
    text = line * (size // 10) + "x" * (size % 10)
    return check_rules.check_doc_size(path, text)


def test_doc_size_limits():
    for path, limit in (
        ("CLAUDE.md", 4096),
        ("routes/db/CLAUDE.md", 2048),
        (".claude/skills/add-widget/SKILL.md", 3072),
        ("agent-index/backend/widgets.md", 20480),
        ("AGENTS.md", None),
        ("agent-index/generated/api-routes/widgets.md", None),
    ):
        if limit is None:
            assert _size(path, 50_000) == [], path
            continue
        assert _size(path, limit) == [], path
        hits = _size(path, limit + 1)
        assert _rules(hits) == [(1, "doc-size")], path
        assert f"{limit + 1} bytes" in hits[0].message


def test_doc_size_counts_lf_line_endings():
    assert _size("routes/db/CLAUDE.md", 2040, newline="\r\n") == []


# ── the repository ───────────────────────────────────────────────────────────


def test_relative_agent_doc_links():
    known = check_rules.Known(frozenset({".claude/skills/change-item/SKILL.md"}), frozenset())
    text = _src("""
        [recipe](../.claude/skills/change-item/SKILL.md#steps)
        [web](https://example.com/missing)
        [here](#heading)
        [missing](missing.md "title")
        [`outside`](../../missing.md)
        `ignore [inline example](ignored.md)`
        <!-- [ignored](missing.md) -->
        ```md
        [ignored](missing.md)
        ```
    """)
    assert _rules(check_rules.check_doc_links("agent-index/README.md", text, known)) == [
        (4, "doc-link"),
        (5, "doc-link"),
    ]


@pytest.mark.parametrize("built", [True, False])
def test_generated_index_is_checked_when_built_and_skipped_before(monkeypatch, tmp_path, built):
    """Git ignores ``agent-index/generated/``: a name there must still exist once the folder is built."""
    monkeypatch.setattr(check_rules, "ROOT", tmp_path)
    monkeypatch.setattr(check_rules, "_git_ignored", lambda path: True)
    if built:
        (tmp_path / "agent-index/generated/impact").mkdir(parents=True)
        (tmp_path / "agent-index/generated/impact/README.md").write_text("", encoding="utf-8")
    known = check_rules.known_names(["agent-index/README.md", *check_rules.generated_files()])
    text = (
        "`agent-index/generated/impact/`, `generated/gone.md`\n[a](generated/impact/README.md) [b](generated/gone.md)\n"
    )
    hits = check_rules.check_doc_names("agent-index/README.md", text, known)
    hits += check_rules.check_doc_links("agent-index/README.md", text, known)
    assert _rules(hits) == ([(1, "doc-name"), (2, "doc-link")] if built else [])


def test_skill_metadata_and_references():
    path = ".claude/skills/change-item/SKILL.md"
    frontmatter = "---\nname: change-item\ndescription: Use for an item change.\n---\n"
    assert check_rules.skill_description(path, frontmatter) == "Use for an item change."
    for bad in (
        frontmatter.replace("name: change-item", "name: change-other"),
        frontmatter.replace("Use for an item change.", ""),
        frontmatter.replace("description:", "name:"),
        "# Missing frontmatter",
    ):
        assert _rules(check_rules.check_skills(path, bad, {"change-item"})) == [(1, "skill-frontmatter")]
    text = frontmatter + "Read the `change-item` skill.\nUse the missing-item skill.\n```\nother-item skill\n```\n"
    assert _rules(check_rules.check_skills(path, text, {"change-item"})) == [(6, "skill-ref")]


def test_repository_follows_the_rules(capsys):
    assert check_rules.main([]) == 0, capsys.readouterr().out
