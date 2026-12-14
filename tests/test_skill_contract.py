#!/usr/bin/env python3
"""Contract tests locking skills/**/*.md against the live `steer` CLI parser."""

from __future__ import annotations

import argparse
import io
import re
import shlex
import struct
import sys
import tempfile
import zlib
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock
import unittest
from pathlib import Path
from typing import Dict, List, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import steer_cli  # noqa: E402

MAX_AGENT_SKILL_LINES = 150
MAX_ROUTINE_SKILL_LINES = 120
# Skills hold judgment; syntax lives in `steer --skill`. Byte caps keep verb tables from growing back.
MAX_SKILL_BYTES = 12 * 1024
SKILL_BYTE_CAPS = {"steer-card": 8 * 1024}
VERSION_NUMBER_RE = re.compile(r"(?<![\w.])v?\d+\.\d+\.\d+(?!\.?\d)|(?<![\w.])v\d+\.\d+(?![\w.])")  # 127.0.0.1 is an address
EXPECTED_ROUTINE_SKILLS = ("balance-deck-curate", "evenings-back", "stale-queue-sweep", "product-council")

# Explicit, small allowlist for verified prose/placeholder snippets that start with `steer `
# inside backticks (never used to silence real flag or verb drift).
INLINE_PROSE_ALLOWLIST: Set[str] = {
    # Generic placeholder syntax in documentation (e.g. `steer <verb> ...`)
    "steer <verb>",
}

FENCE_RE = re.compile(r"^```([A-Za-z0-9_-]*)\s*$")
INLINE_CODE_RE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def _introspect_parser(parser: argparse.ArgumentParser) -> Dict[str, object]:
    flags: Set[str] = set()
    subs: Dict[str, Dict[str, object]] = {}
    for action in parser._actions:
        for opt in action.option_strings:
            flags.add(opt)
        if isinstance(action, argparse._SubParsersAction):
            for name, subp in action.choices.items():
                subs[name] = _introspect_parser(subp)
    return {"flags": flags, "subs": subs}


def _parse_frontmatter(text: str, rel: str) -> Tuple[Dict[str, str], Dict[str, int]]:
    """Parse simple YAML frontmatter, returning (fields, line_counts_per_key)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise AssertionError(f"{rel}: missing YAML frontmatter opening ---")
    end = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end = idx
            break
    if end is None:
        raise AssertionError(f"{rel}: missing YAML frontmatter closing ---")

    fields: Dict[str, str] = {}
    key_lines: Dict[str, int] = {}
    cur_key: str | None = None
    for raw in lines[1:end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0].isspace():
            if cur_key is None:
                raise AssertionError(f"{rel}: indented frontmatter line without key: {raw!r}")
            key_lines[cur_key] += 1
            fields[cur_key] = (fields[cur_key] + "\n" + raw.strip()).strip()
            continue
        if ":" not in raw:
            raise AssertionError(f"{rel}: malformed frontmatter line: {raw!r}")
        k, v = raw.split(":", 1)
        cur_key = k.strip()
        val = v.strip()
        if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            val = val[1:-1]
        fields[cur_key] = val
        key_lines[cur_key] = 1
    return fields, key_lines


def _split_shell_statements(block_text: str) -> List[str]:
    """Join continuation lines and multiline quoted strings into logical shell statements."""
    statements: List[str] = []
    buf: List[str] = []
    in_single = False
    in_double = False
    in_dollar_single = False

    def _flush() -> None:
        joined = "\n".join(buf).strip()
        if joined:
            statements.append(joined)
        buf.clear()

    for raw_line in block_text.splitlines():
        if not buf and (not raw_line.strip() or raw_line.lstrip().startswith("#")):
            continue
        line = raw_line
        buf.append(line)

        # Track quote state across this line to detect multiline '...' / $"..." / $'...' strings.
        i = 0
        escaped = False
        while i < len(line):
            ch = line[i]
            if in_dollar_single:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == "'":
                    in_dollar_single = False
            elif in_single:
                if ch == "'":
                    in_single = False
            elif in_double:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_double = False
            else:
                if ch == "#" and (i == 0 or line[i - 1].isspace()):
                    break
                if ch == "\\" and i + 1 < len(line):
                    i += 2
                    continue
                if ch == "$" and i + 1 < len(line) and line[i + 1] == "'":
                    in_dollar_single = True
                    i += 2
                    continue
                if ch == "'":
                    in_single = True
                elif ch == '"':
                    in_double = True
            i += 1

        continues = (
            in_single
            or in_double
            or in_dollar_single
            or line.rstrip().endswith("\\")
        )
        if not continues:
            _flush()
    _flush()
    return statements


def _tokenize_command(stmt: str) -> List[List[str]]:
    """Split a shell statement on &&, ||, ;, | into individual argv lists."""
    # Decode ANSI-C strings without executing shell code, preserving actual context newlines.
    def ansi_quote(match):
        content = match.group(0)[2:-1]
        escapes = {"n": "\n", "t": "\t", "r": "\r", "'": "'", "\\": "\\"}
        return shlex.quote(re.sub(r"\\(.)", lambda m: escapes.get(m[1], "\\" + m[1]), content))

    cleaned = re.sub(r"\$'([^'\\]|\\.)*'", ansi_quote, stmt, flags=re.S)
    # Collapse backslash-newline continuations.
    cleaned = re.sub(r"\\\n\s*", " ", cleaned)
    lexer = shlex.shlex(cleaned, posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    lexer.commenters = "#"
    try:
        tokens = list(lexer)
    except ValueError:
        # Fallback for illustrative unbalanced quotes in prose snippets.
        tokens = cleaned.split()

    cmds: List[List[str]] = []
    cur: List[str] = []
    for tok in tokens:
        if tok in ("&&", "||", ";", "|"):
            if cur:
                cmds.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        cmds.append(cur)
    return cmds


def _extract_steer_commands(md_path: Path) -> List[Tuple[str, str, List[str]]]:
    """Return list of (source_kind, raw_snippet, argv) for every `steer ...` command in md_path."""
    text = md_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    found: List[Tuple[str, str, List[str]]] = []

    in_fence = False
    fence_lang = ""
    fence_lines: List[str] = []

    for lineno, line in enumerate(lines, start=1):
        m = FENCE_RE.match(line.strip())
        if m:
            if not in_fence:
                in_fence = True
                fence_lang = m.group(1).lower()
                fence_lines = []
            else:
                if fence_lang in ("", "bash", "sh", "shell", "zsh"):
                    for stmt in _split_shell_statements("\n".join(fence_lines)):
                        for argv in _tokenize_command(stmt):
                            # Strip leading env var assignments like FOO=1 steer ...
                            idx = 0
                            while idx < len(argv) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", argv[idx]):
                                idx += 1
                            cmd = argv[idx:]
                            if cmd and cmd[0] == "steer" and len(cmd) >= 2:
                                found.append((f"fenced@L{lineno}", stmt, cmd))
                in_fence = False
                fence_lang = ""
                fence_lines = []
            continue

        if in_fence:
            fence_lines.append(line)
            continue

        for im in INLINE_CODE_RE.finditer(line):
            snippet = im.group(1).strip()
            if not snippet.startswith("steer ") and " steer " not in snippet:
                continue
            for argv in _tokenize_command(snippet):
                idx = 0
                while idx < len(argv) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", argv[idx]):
                    idx += 1
                cmd = argv[idx:]
                if cmd and cmd[0] == "steer" and len(cmd) >= 2:
                    found.append((f"inline@L{lineno}", snippet, cmd))

    return found


def _validate_command(argv: List[str], cli_spec: Dict[str, object]) -> str | None:
    """Validate one parsed `steer ...` argv against live argparse spec. Returns error message or None."""
    subs = cli_spec["subs"]
    global_flags = cli_spec["flags"]
    assert isinstance(subs, dict) and isinstance(global_flags, set)

    verb = argv[1]
    if verb in global_flags:
        return None
    if verb not in subs:
        return f"unknown `steer` verb {verb!r}"

    verb_spec = subs[verb]
    verb_flags: Set[str] = set(verb_spec["flags"]) | global_flags
    sub_map: Dict[str, Dict[str, object]] = verb_spec["subs"]

    rest = argv[2:]
    active_flags = verb_flags
    if sub_map and rest:
        first = rest[0]
        if not first.startswith("-"):
            if first not in sub_map:
                return f"unknown subverb `steer {verb} {first}`"
            active_flags = set(sub_map[first]["flags"]) | verb_flags
            rest = rest[1:]

    for tok in rest:
        if tok == "--":
            break
        if not tok.startswith("-") or tok == "-" or any(c.isspace() for c in tok):
            continue
        if tok in ("--...", "..."):
            continue
        flag = tok.split("=", 1)[0]
        if re.fullmatch(r"-\d+(\.\d+)?", flag):
            continue
        if flag not in active_flags:
            return f"unknown flag {flag!r} for `steer {verb}`"
    return None


class SkillContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cli_spec = _introspect_parser(steer_cli.build_parser())
        cls.md_files = sorted(SKILLS_DIR.rglob("*.md"))
        cls.skill_files = sorted(SKILLS_DIR.glob("*/SKILL.md"))
        # The manual `steer --skill` prints is held to the same contract as the skills that point at it.
        import steer_manual

        cls._manual_tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._manual_tmp.cleanup)
        cls.manual_md = Path(cls._manual_tmp.name) / "steer-manual.md"
        cls.manual_md.write_text(steer_manual.manual_text(steer_cli.build_parser()), encoding="utf-8")
        cls.command_sources = [(md, md.relative_to(ROOT).as_posix()) for md in cls.md_files] + [(cls.manual_md, "steer --skill")]

    def test_skills_stay_small_and_state_no_version_or_home_path(self) -> None:
        for skill_md in self.skill_files:
            rel = skill_md.relative_to(ROOT).as_posix()
            data = skill_md.read_bytes()
            cap = SKILL_BYTE_CAPS.get(skill_md.parent.name, MAX_SKILL_BYTES)
            self.assertLessEqual(len(data), cap, f"{rel}: {len(data)} bytes (cap {cap}); move syntax to `steer --skill`")
            for lineno, line in enumerate(data.decode("utf-8").splitlines(), start=1):
                self.assertIsNone(VERSION_NUMBER_RE.search(line), f"{rel}:L{lineno}: states a version number")
                self.assertNotIn("/home", line, f"{rel}:L{lineno}: states a /home path")
                self.assertNotIn("/Users", line, f"{rel}:L{lineno}: states a /Users path")

    def test_steer_card_points_at_the_manual_instead_of_restating_it(self) -> None:
        text = (SKILLS_DIR / "steer-card" / "SKILL.md").read_text(encoding="utf-8")
        for pointer in ("`steer --skill`", "`steer <verb> --help`", "`steer schema --json`", "`steer changelog --since <version>`"):
            self.assertIn(pointer, text)
        self.assertNotIn("```bash", text, "steer-card restates command syntax; put examples in the manual")
        manual = self.manual_md.read_text(encoding="utf-8")
        for verb in ("ask", "action", "notice", "reply", "ack", "fold", "alert", "breakdown"):
            self.assertIn(f"`steer {verb}`", manual)

    def test_frontmatter_names_descriptions_and_line_budgets(self) -> None:
        self.assertTrue(self.skill_files, "expected at least one skills/*/SKILL.md")
        seen_routines: Set[str] = set()
        for skill_md in self.skill_files:
            rel = skill_md.relative_to(ROOT).as_posix()
            text = skill_md.read_text(encoding="utf-8")
            lines = text.splitlines()
            fields, key_lines = _parse_frontmatter(text, rel)

            self.assertEqual(
                fields.get("name"),
                skill_md.parent.name,
                f"{rel}: frontmatter name {fields.get('name')!r} != dir {skill_md.parent.name!r}",
            )
            self.assertTrue(fields.get("description"), f"{rel}: missing description in frontmatter")
            self.assertEqual(
                key_lines.get("description"),
                1,
                f"{rel}: frontmatter description must be <= 1 line (got {key_lines.get('description')})",
            )

            kind = fields.get("kind", "")
            if kind == "routine":
                seen_routines.add(skill_md.parent.name)
                self.assertLessEqual(
                    len(lines),
                    MAX_ROUTINE_SKILL_LINES,
                    f"{rel}: routine skill is {len(lines)} lines (limit {MAX_ROUTINE_SKILL_LINES})",
                )
            else:
                self.assertLessEqual(
                    len(lines),
                    MAX_AGENT_SKILL_LINES,
                    f"{rel}: agent skill is {len(lines)} lines (limit {MAX_AGENT_SKILL_LINES})",
                )

        for name in EXPECTED_ROUTINE_SKILLS:
            self.assertIn(name, seen_routines, f"skills/{name}/SKILL.md must declare `kind: routine`")

    def test_relative_markdown_links_resolve(self) -> None:
        for md in self.md_files:
            rel = md.relative_to(ROOT).as_posix()
            text = md.read_text(encoding="utf-8")
            in_fence = False
            for lineno, line in enumerate(text.splitlines(), start=1):
                if FENCE_RE.match(line.strip()):
                    in_fence = not in_fence
                    continue
                if in_fence:
                    continue
                for m in MD_LINK_RE.finditer(line):
                    raw_target = m.group(1).strip()
                    if not raw_target or raw_target.startswith(("http://", "https://", "mailto:", "#")):
                        continue
                    path_part = raw_target.split("#", 1)[0].split("?", 1)[0].strip()
                    if not path_part:
                        continue
                    resolved = (md.parent / path_part).resolve()
                    try:
                        resolved.relative_to(ROOT.resolve())
                    except ValueError:
                        self.fail(f"{rel}:L{lineno}: link {raw_target!r} escapes repo root")
                    self.assertTrue(
                        resolved.exists(),
                        f"{rel}:L{lineno}: broken relative link {raw_target!r} -> {resolved}",
                    )

    def test_all_documented_steer_commands_match_live_cli_parser(self) -> None:
        checked = 0
        for md, rel in self.command_sources:
            for loc, raw, argv in _extract_steer_commands(md):
                norm = " ".join(argv[:2])
                if norm in INLINE_PROSE_ALLOWLIST or raw.strip() in INLINE_PROSE_ALLOWLIST:
                    continue
                err = _validate_command(argv, self.cli_spec)
                self.assertIsNone(err, f"{rel} ({loc}): {err} in {raw!r}")
                checked += 1

        self.assertGreater(checked, 20, "expected to validate >20 `steer ...` commands across skills/")

    def test_fenced_card_examples_pass_dry_run(self) -> None:
        # External files are sample inputs, while every documented flag and inline value stays intact.
        with tempfile.TemporaryDirectory() as tmp:
            context = Path(tmp) / "context.md"
            context.write_text("## Current state\n- Status: Ready for review\n")
            image = Path(tmp) / "visual.png"
            def chunk(kind, body):
                return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
            image.write_bytes(b"\x89PNG\r\n\x1a\n" +
                              chunk(b"IHDR", struct.pack(">IIBBBBB", 390, 20, 8, 2, 0, 0, 0)) +
                              chunk(b"IDAT", zlib.compress(b"\0" * (390 * 3 + 1) * 20)) + chunk(b"IEND", b""))
            checked = 0
            for md, rel in self.command_sources:
                for loc, raw, argv in _extract_steer_commands(md):
                    if not loc.startswith("fenced") or argv[1] not in ("ask", "action", "notice", "fold", "ack"):
                        continue
                    args = [a for a in argv[1:] if a not in ("--send", "--dry-run")]
                    for flag, path in (("--context-file", context), ("--attach", image)):
                        for idx, arg in enumerate(args):
                            if arg == flag:
                                args[idx + 1] = str(path)
                    output, errors = io.StringIO(), io.StringIO()
                    with self.subTest(file=rel, loc=loc, command=raw):
                        with redirect_stdout(output), redirect_stderr(errors), mock.patch(
                            "steer_cli.send_via_local_desk", side_effect=AssertionError("dry run sent a card")
                        ):
                            rc = steer_cli.main([*args, "--dry-run", "--json"], override_user=steer_cli.OPERATOR_USERNAME)
                        self.assertEqual(rc, 0, output.getvalue() + errors.getvalue())
                    checked += 1
            self.assertGreater(checked, 10)

    def test_validator_rejects_unknown_verb_subverb_and_flag(self) -> None:
        self.assertIsNotNone(_validate_command(["steer", "bogus-verb"], self.cli_spec))
        self.assertIsNotNone(_validate_command(["steer", "visual", "bogus-sub"], self.cli_spec))
        self.assertIsNotNone(_validate_command(["steer", "init", "--bogus-flag"], self.cli_spec))
        self.assertIsNone(_validate_command(["steer", "init", "--herdr-mods", "--json"], self.cli_spec))

    def test_every_top_level_cli_verb_is_documented_in_skills(self) -> None:
        subs = self.cli_spec["subs"]
        assert isinstance(subs, dict)
        documented: Set[str] = set()
        for md in self.md_files:
            for _loc, _raw, argv in _extract_steer_commands(md):
                if len(argv) >= 2 and argv[1] in subs:
                    documented.add(argv[1])
        missing = sorted(set(subs.keys()) - documented)
        self.assertEqual(
            missing,
            [],
            f"top-level CLI verb(s) missing from skills/**/*.md: {missing}",
        )


if __name__ == "__main__":
    unittest.main()
