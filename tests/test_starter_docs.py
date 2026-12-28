"""README.md, the markdown docs it points to (docs/reference.md, which
holds what the README used to say, and docs/architecture.md) and the
starter pages (docs/starter/*.html) describe the
findings guide flow, and every command they name is real (findings guide
design, owner 2026-11-25, build step 6: "Docs: the starter pages and the
README").

A reader copies commands from these pages, so a command Ascender does not
have would send them looking for another way. Each `ascender ...` the
docs name (README: in backticks and in fenced blocks; the pages: in
<code> and in the terminal <pre> blocks) is parsed with
ascender.cli.build_parser(), after its placeholders get sample values.
Parse only: nothing runs.

Also:

- every page is well-formed enough to read (each main tag closed, in
  order), and every link between the pages points at a page, and a part
  of it, that exists;
- the words a person reads say "finding", "flag" and "waiting on you",
  never the old words (tests/words_check.py; code and file names keep
  their names);
- together they name the guide's parts: the map, the page, the chat
  guide, the standing rule, the cost limit, the notify command, and what
  still needs the owner (rung 3, filing on GitHub);
- they name no real person. (No real cluster either, but that check is
  local: scripts/check_no_real_values.py reads the real values from the
  workspace, so no test can.)
- setup.html's numbered steps and its checklist follow the setup step
  list in code (ascender/bootstrap/steps.py), in order and each in its own
  phase, then phase F; the step numbers run on from list to list, and the
  lead says how many steps there are.
"""
from __future__ import annotations

import argparse
import contextlib
import html
import io
import re
import shlex
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from ascender import cli
from words_check import old_words

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
#: The markdown docs: the README, and the two it points to that name
#: commands (the reference holds what the README used to say).
MARKDOWN = (README, ROOT / "docs" / "reference.md", ROOT / "docs" / "architecture.md")


def _md(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()
STARTER = ROOT / "docs" / "starter"
PAGES = ("index.html", "how-to-use.html", "architecture.html", "setup.html", "daily.html")

#: Fragments that name a command without being a whole one: a list of
#: subcommands, or a command named to say what it is, not to be run as
#: written. Their subcommand words are still checked.
SKIP = {
    "ascender": "names the program itself",
    "ascender ask": "names the command; its whole form is given too",
    "ascender case merge|split|close|reopen": "lists the owner's choices on a finding",
    "ascender case merge": "names the command; the page says what it does",
    "ascender case file": "names the filing step a scheduled session may never run",
    "ascender case goal": "names the command; its whole form is given too",
    "ascender group draft|check|apply": "lists the grouping commands",
    "ascender group draft": "names the first grouping step; edit and apply follow",
    "ascender inbox answer": "names the command; its whole form is given too",
    "ascender case stale": "names the command (the owner's choice on a paused finding)",
    "ascender knowledge approve": "names a command only the owner runs",
    "ascender knowledge draft": "names the command; it takes many fields (its --help lists them)",
    "ascender objective questions|draft|check": "lists the goal interview's steps",
    "ascender objective change draft|approve|reject|list|show": "lists the goal change commands",
    "ascender record": "names the recorder command family (`ascender record daily` is whole)",
    "ascender cluster change": "names the cluster.yaml change family (the owner's go)",
    "ascender cluster change draft": "names the command; its edits are many (its --help lists them)",
    "ascender cluster change draft --file": "names the option the cluster setup skill uses "
                                            "(its whole form needs --why and --by)",
    "ascender bootstrap guard": "names the guard command; its whole form is given too",
    "ascender bootstrap files approve": "names the command; its whole form is given too",
    "ascender rules adopt": "names the command; its whole form is given too",
    "ascender standing-rule set": "names the agent's route; its whole form is given too",
}

#: Placeholder words and what to put in their place, with why.
SAMPLES = {
    "ID": "c-1",            # a finding's ID (case_id)
    "ITEM": "item-1",       # an inbox item's ID
    "NAME": "owner",        # your name, for --who
    "P": "alpha",           # a pool ID
    "D": "2026-11-25",      # a day
    "F": "group.yaml",      # a grouping file
    "H": "1",               # hours, for --limit-hours
    "QUESTION": "why?",     # your own question
    "R": "a reason",
    "N": "a note",          # a note, for --note
    "C": "go",              # a choice, for --choice
    "<day>": "2026-11-25",
    "<new>": "alpha-epp-v3",
    "<rule>": "a-rule",
    "…": "x",
}
#: An option whose placeholder needs a value of its own kind.
OPTION_SAMPLES = {"--limit-dollars": "5", "--limit-hours": "1", "--day": "2026-11-25",
                  "--since": "2026-11-25"}


# --------------------------------------------------------------------------- #
# Reading the docs
# --------------------------------------------------------------------------- #

#: Tags whose text is code, not prose.
_CODE_TAGS = {"code", "pre"}
#: Tags whose text is neither (style and script).
_HIDDEN_TAGS = {"style", "script"}
#: Tags that must be closed, in order.
_MAIN_TAGS = {"html", "head", "body", "header", "nav", "main", "aside", "section", "div",
              "footer", "figure", "figcaption", "table", "tr", "td", "th", "ul", "ol", "li",
              "dl", "dt", "dd", "pre", "code", "p", "h1", "h2", "h3", "h4", "a", "span",
              "svg", "g", "text", "defs", "marker", "strong", "em", "b", "small", "button"}
_VOID = {"meta", "link", "br", "hr", "img", "input", "path", "rect", "circle", "i"}


class Page(HTMLParser):
    """One page's prose, code spans, terminal blocks, links, ids and any
    tag left open or closed out of order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.problems: list[str] = []
        self.prose: list[str] = []
        self.codes: list[str] = []
        self.pres: list[str] = []
        self.hrefs: list[str] = []
        self.nav: list[str] = []
        self.ids: set[str] = set()
        self._code: list[list[str]] = []
        self._pre: list[list[str]] = []
        self._skip_span = 0
        self._in_nav = 0
        self._hidden = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        for k in ("aria-label", "title", "alt"):
            if a.get(k):
                self.prose.append(" " + a[k] + " ")
        if tag == "a" and a.get("href"):
            self.hrefs.append(a["href"])
            if self._in_nav:
                self.nav.append(a["href"])
        if tag in _VOID or tag.endswith("/"):
            return
        if tag == "nav":
            self._in_nav += 1
        if tag in _HIDDEN_TAGS:
            self._hidden += 1
        if tag == "code":
            self._code.append([])
        if tag == "pre":
            self._pre.append([])
        if tag == "span" and self._pre and a.get("class") in ("p", "c"):
            # A prompt ("$ ") or a # comment in a terminal block.
            self._skip_span += 1
            self.stack.append("span:skip")
            return
        self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        if not self.stack:
            self.problems.append(f"</{tag}> with nothing open")
            return
        top = self.stack.pop()
        if top == "span:skip":
            self._skip_span -= 1
            top = "span"
        if top != tag:
            self.problems.append(f"</{tag}> closes <{top}>")
        if tag == "nav":
            self._in_nav -= 1
        if tag in _HIDDEN_TAGS:
            self._hidden -= 1
        if tag == "code" and self._code:
            text = "".join(self._code.pop())
            if not self._pre:
                self.codes.append(text)
        if tag == "pre" and self._pre:
            self.pres.append("".join(self._pre.pop()))

    def handle_data(self, data):
        if self._hidden:
            return
        if self._pre:
            if not self._skip_span:
                self._pre[-1].append(data)
            return
        if self._code:
            self._code[-1].append(data)
            return
        self.prose.append(data)

    def close(self):
        super().close()
        left = [t for t in self.stack if t.split(":")[0] in _MAIN_TAGS]
        if left:
            self.problems.append(f"left open: {left}")


def _page(name: str) -> Page:
    p = Page()
    p.feed((STARTER / name).read_text(encoding="utf-8"))
    p.close()
    return p


def _strip_fences(text: str) -> str:
    return re.sub(r"^[ \t]*```.*?^[ \t]*```", "", text, flags=re.S | re.M)


def _readme_commands(path: Path = README) -> list[str]:
    text = path.read_text(encoding="utf-8")
    out = []
    for m in re.finditer(r"^[ \t]*```[^\n]*\n(.*?)^[ \t]*```", text, flags=re.S | re.M):
        out += _block_commands(m.group(1))
    for m in re.finditer(r"`([^`]+)`", _strip_fences(text)):
        out += _span_command(m.group(1))
    return out


def _span_command(span: str) -> list[str]:
    span = " ".join(span.split())
    span = re.sub(r"^(?:\S*/)?\.venv/bin/ascender\b", "ascender", span)
    return [span] if span == "ascender" or span.startswith("ascender ") else []


def _block_commands(block: str) -> list[str]:
    """The `ascender ...` lines of a terminal block: a prompt is dropped,
    and so is a # comment after the command."""
    out = []
    for line in block.splitlines():
        line = line.strip()
        line = re.sub(r"^\$\s*", "", line)
        line = re.sub(r"\s+#.*$", "", line)
        out += _span_command(line)
    return out


def _page_commands(p: Page) -> list[str]:
    out = []
    for c in p.codes:
        out += _span_command(c)
    for block in p.pres:
        out += _block_commands(block)
    return out


def _all_commands() -> list[tuple[str, str]]:
    out = [(_md(m), c) for m in MARKDOWN for c in dict.fromkeys(_readme_commands(m))]
    for name in PAGES:
        out += [(name, c) for c in dict.fromkeys(_page_commands(_page(name)))]
    return out


# --------------------------------------------------------------------------- #
# Parsing a command
# --------------------------------------------------------------------------- #

def _subparsers(p: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for a in p._actions:
        if isinstance(a, argparse._SubParsersAction):
            return dict(a.choices)
    return {}


def _walk(words: list[str]) -> tuple[argparse.ArgumentParser, int]:
    p, n = cli.build_parser(), 0
    for w in words:
        subs = _subparsers(p)
        if w not in subs:
            break
        p, n = subs[w], n + 1
    return p, n


def _argv(cmd: str) -> list[str]:
    """The command as arguments, with sample values in place of
    placeholders. `[...]` parts are kept (each is a real option), `...` is
    dropped, and `a|b` takes `a`."""
    s = cmd.replace("[", " ").replace("]", " ")
    words = [w for w in shlex.split(s) if w not in ("...",)]
    out = []
    for i, w in enumerate(words):
        prev = words[i - 1] if i else ""
        if "|" in w and not w.startswith("<"):
            w = w.split("|")[0]
        if prev in OPTION_SAMPLES and (w in SAMPLES or re.fullmatch(r"[A-Z]+", w)):
            w = OPTION_SAMPLES[prev]
        elif w in SAMPLES:
            w = SAMPLES[w]
        elif "…" in w:
            w = w.replace("…", "x")
        out.append(w)
    return out[1:]


def _parses(cmd: str) -> tuple[bool, str]:
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            args = cli.build_parser().parse_args(_argv(cmd))
    except SystemExit:
        return False, err.getvalue()
    return bool(callable(getattr(args, "func", None)) or getattr(args, "command", None)), ""


# --------------------------------------------------------------------------- #
# (a) Every command named parses
# --------------------------------------------------------------------------- #

def test_the_docs_name_commands_at_all():
    """The reader finds the commands; a change that breaks it is caught."""
    assert len(dict.fromkeys(c for m in MARKDOWN for c in _readme_commands(m))) >= 25
    for name in PAGES:
        assert len(_page_commands(_page(name))) >= 3, name


@pytest.mark.parametrize("where,cmd", _all_commands(), ids=lambda v: v)
def test_every_ascender_command_in_the_docs_parses(where, cmd):
    if cmd in SKIP:
        words = shlex.split(cmd)[1:]
        words = [w.split("|")[0] for w in words if not w.startswith("-")]
        sub, n = _walk(words)
        assert n == len(words), f"{where}: {cmd!r}: no such command ({SKIP[cmd]})"
        return
    ok, err = _parses(cmd)
    assert ok, f"{where}: `{cmd}` does not parse as {_argv(cmd)}: {err}"


def test_the_skip_list_holds_only_fragments_the_docs_still_name():
    named = {c for _, c in _all_commands()}
    assert not set(SKIP) - named, set(SKIP) - named


def test_a_made_up_command_is_caught():
    """The check itself fails on a command Ascender does not have."""
    assert not _parses("ascender map --top --price")[0]
    assert not _parses("ascender standing-rule enable --who NAME")[0]
    assert not _parses("ascender move-on notifyy")[0]
    assert _parses("ascender map --costs --limit-hours H --limit-dollars D")[0]


def test_a_prompt_and_a_comment_are_not_part_of_a_command():
    assert _block_commands("$ .venv/bin/ascender tick   # prints what it would do\n") == [
        "ascender tick"]
    p = Page()
    p.feed('<pre><span class="p">$ </span>ascender inbox apply  '
           '<span class="c"># acts once</span>\n<span class="c"># ascender nope</span></pre>')
    p.close()
    assert _page_commands(p) == ["ascender inbox apply"]


# --------------------------------------------------------------------------- #
# (b) The pages parse, and their links work
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", PAGES)
def test_each_page_closes_every_main_tag(name):
    p = _page(name)
    assert p.problems == [], (name, p.problems[:5])


def test_an_unclosed_tag_is_caught():
    p = Page()
    p.feed("<main><section><p>one</section></main>")
    p.close()
    assert p.problems


@pytest.mark.parametrize("name", PAGES)
def test_each_nav_link_points_at_a_page_that_exists(name):
    p = _page(name)
    assert p.nav == list(PAGES), (name, p.nav)
    for href in p.nav:
        assert (STARTER / href).is_file(), href


@pytest.mark.parametrize("name", PAGES)
def test_each_link_between_the_pages_finds_its_page_and_its_part(name):
    p = _page(name)
    pages = {n: _page(n) for n in PAGES}
    for href in p.hrefs:
        if re.match(r"^[a-z]+:", href):
            continue
        target, _, frag = href.partition("#")
        target = target or name
        assert (STARTER / target).is_file(), (name, href)
        if frag:
            assert frag in pages[target].ids, (name, href)


# --------------------------------------------------------------------------- #
# (c) The words a person reads
# --------------------------------------------------------------------------- #

def _page_prose(name: str) -> str:
    return " ".join(_page(name).prose)


@pytest.mark.parametrize("name", PAGES)
def test_each_page_says_finding_and_flag_not_the_old_words(name):
    assert old_words(_page_prose(name)) == []


@pytest.mark.parametrize("path", MARKDOWN, ids=_md)
def test_the_readme_says_finding_and_flag_not_the_old_words(path):
    assert old_words(path.read_text(encoding="utf-8")) == []


def test_the_old_words_are_caught_in_page_prose():
    p = Page()
    p.feed("<p>Each case has signals here. <code>ascender case show ID</code></p>")
    p.close()
    assert len(old_words(" ".join(p.prose))) == 2


def test_no_doc_says_one_stage_per_session_or_a_typed_code_on_the_page():
    for text in [m.read_text(encoding="utf-8") for m in MARKDOWN] + [_page_prose(n) for n in PAGES]:
        t = " ".join(text.split()).lower()
        assert "one stage per session" not in t
        assert "short code typed in" not in t


# --------------------------------------------------------------------------- #
# (d) The guide's parts are named
# --------------------------------------------------------------------------- #

def _all_text() -> str:
    parts = [m.read_text(encoding="utf-8") for m in MARKDOWN]
    parts += [html.unescape(re.sub(r"<[^>]+>", " ", (STARTER / n).read_text(encoding="utf-8")))
              for n in PAGES]
    return " ".join(" ".join(parts).split())


@pytest.mark.parametrize("phrase", [
    "ascender map", "ascender map --top", "ascender map --case ID", "ascender map --costs",
    "ascender ui", "ascender-guide", "ascender standing-rule on --who",
    "ascender standing-rule off --who", "ascender standing-rule show", "free_run_limit",
    "notify_command", "ascender move-on notify", "ascender move-on", "guide/run-costs.jsonl",
    "guide/notified.jsonl", "guide/requests/", "Not worth it", "Change the plan",
    "Do this now", '"Needs you"', "Ask about this finding", "helper_command",
    "Configuration", "waiting on you", "decisions wait on you",
    "rung 3", "GitHub", "File it", "short code", "standing-rule",
])
def test_the_docs_name_each_part_of_the_guide(phrase):
    assert phrase.lower() in _all_text().lower(), phrase


@pytest.mark.parametrize("name", PAGES)
def test_each_page_speaks_of_findings(name):
    assert "finding" in _page_prose(name).lower(), name


def test_the_launch_card_names_the_sim_commands_that_run_blis_without_a_go():
    """Only a finding's `blis` run waits for a go card. Ascender's own sim
    commands run the binary too, with none (#209), so the page names them
    and never says nothing calls blis outside the study runtime."""
    text = html.unescape(re.sub(r"<[^>]+>", " ",
                                (STARTER / "architecture.html").read_text(encoding="utf-8")))
    text = " ".join(text.split())
    for cmd in ("ascender sim facts", "ascender sim twin", "ascender sim check",
                "ascender sim recheck"):
        assert cmd in text, cmd
    assert "Nothing calls blis" not in text


# --------------------------------------------------------------------------- #
# (e) No real person
# --------------------------------------------------------------------------- #

def _docs() -> list[tuple[str, str]]:
    """Each doc a person reads: the README, every markdown file in docs/ and
    every file of the starter pages, as (path, text)."""
    out = [(_md(m), m.read_text(encoding="utf-8"))
           for m in (README, *sorted((ROOT / "docs").glob("*.md")))]
    out += [(f"docs/starter/{p.name}", p.read_text(encoding="utf-8"))
            for p in sorted(STARTER.iterdir()) if p.is_file()]
    return out


def _readable(rel: str, text: str) -> str:
    """The text as a person reads it: a page without its tags and with its
    entities decoded, so `<b>Sam</b>&nbsp;White` reads "Sam White"."""
    if rel.endswith(".html"):
        return html.unescape(re.sub(r"<[^>]+>", " ", text))
    return text


def _names(text: str, name: str) -> bool:
    """True when the text holds the whole name: its words in order, with
    only non-word characters between them. Part of a name does not count,
    since many surnames are also common words (White, Page...)."""
    parts = re.findall(r"\w+", name.lower())
    if not parts:
        return False
    return re.search(r"\b" + r"\W+".join(parts) + r"\b", text.lower()) is not None


#: What the docs put where a person goes in `--who` and `--by`.
PLACEHOLDERS = {"NAME", "you", "agent", "<owner>", "Your Name"}
_PERSON_ARG = re.compile(r"""--(?:who|by)[ =]("[^"]*"|'[^']*'|<[^>\s]+>|[^\s`"'<>)*,.;:]+)""")


def _person_args(text: str) -> set[str]:
    """Each value the text gives `--who` or `--by`, without its quotes."""
    return {v.strip("\"'") for v in _PERSON_ARG.findall(text)}


def test_the_docs_name_no_real_person(machine_git_config):
    """Examples say `--who you` or NAME. The git user name on this machine
    is a real person's, so that whole name is not in the docs. A one-word
    name is not looked for: on its own it could be any common word. It reads
    the machine's own git config (the root conftest.py hides it from other
    tests)."""
    try:
        done = subprocess.run(["git", "-C", str(ROOT), "config", "user.name"],
                              capture_output=True, text=True, check=False, timeout=30)
    except OSError:
        pytest.skip("git is not here")
    name = done.stdout.strip()
    if done.returncode != 0 or not re.search(r"\w", name):
        pytest.skip("no git user name on this machine")
    if name in PLACEHOLDERS:
        pytest.skip(f"the git user name is the placeholder {name!r}")
    if len(re.findall(r"\w+", name)) < 2:
        pytest.skip("the git user name is one word, which could be any common word")
    for rel, text in _docs():
        assert not (_names(text, name) or _names(_readable(rel, text), name)), rel


def test_the_docs_put_a_placeholder_where_a_person_goes():
    """Whoever runs the suite: each `--who` and `--by` in the docs is a
    placeholder, never a person's name."""
    for rel, text in _docs():
        assert _person_args(_readable(rel, text)) <= PLACEHOLDERS, rel


def test_a_real_name_is_caught_and_a_common_word_is_not():
    assert _names("Ask Sam White first.", "Sam White")
    assert _names("--who sam\nwhite", "Sam White")
    assert _names("by SAM-WHITE", "Sam White")
    assert _names(_readable("x.html", "<b>Sam</b>&nbsp;White"), "Sam White")
    assert not _names("color: white; --who sam", "Sam White")
    assert not _names("Samwhite", "Sam White")
    assert not _names("Busam Whiteley", "Sam White")
    assert not _names("white", "")
    assert _names("color: white", "White")          # why a one-word name is skipped


def test_a_name_where_a_person_goes_is_caught():
    assert _person_args("`ascender case reject ID --who Sam`") == {"Sam"}
    assert _person_args('--who "Sam White" --by=robin') == {"Sam White", "robin"}
    assert _person_args(_readable("x.html", "<code>--who &lt;owner&gt;</code>")) == {"<owner>"}
    assert _person_args("--who NAME, then --by agent; `--who`.") <= PLACEHOLDERS
    # A page that only names the flag, in a table: the next cell is no value.
    assert _person_args(_readable("x.html", "<td><code>--who</code></td><td>no</td>")) == set()


# --------------------------------------------------------------------------- #
# (f) The setup page follows the code's step list
# --------------------------------------------------------------------------- #
#
# The skill, `ascender bootstrap
# status` and setup.html's checklist follow one list of setup steps
# (ascender/bootstrap/steps.py), so they can't drift apart. Each setup step
# on the page and in the checklist carries its name as data-step; the
# steps after setup (phase F) carry none.

_NUMBER_WORDS = {12: "Twelve", 13: "Thirteen", 14: "Fourteen", 15: "Fifteen", 16: "Sixteen",
                 17: "Seventeen", 18: "Eighteen", 19: "Nineteen", 20: "Twenty"}


class SetupSteps(HTMLParser):
    """setup.html's numbered steps (each `<ol class="steps">`'s own
    `<li>`s, with the phase letter of the section they are in and where
    the list's count starts) and the checklist's items."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.steps: list[tuple[str, str | None]] = []   # (phase, data-step)
        self.resets: list[tuple[int, int]] = []          # (counter-reset, steps before)
        self.checklist: list[str | None] = []
        self._phase = ""
        self._in_h2 = False
        self._ol_depth: list[int] = []   # depth of each open <ol class="steps">
        self._check_depth: int | None = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            return
        a = dict(attrs)
        self._depth += 1
        if tag == "h2":
            self._in_h2 = True
        if tag == "ol" and "steps" in (a.get("class") or "").split():
            m = re.search(r"counter-reset:\s*step\s+(\d+)", a.get("style") or "")
            self.resets.append((int(m.group(1)) if m else 0, len(self.steps)))
            self._ol_depth.append(self._depth)
        if tag == "ul" and "check" in (a.get("class") or "").split():
            self._check_depth = self._depth
        if tag == "li":
            if self._ol_depth and self._depth == self._ol_depth[-1] + 1:
                self.steps.append((self._phase, a.get("data-step")))
            if self._check_depth is not None and self._depth == self._check_depth + 1:
                self.checklist.append(a.get("data-step"))

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        if tag == "h2":
            self._in_h2 = False
        if tag == "ol" and self._ol_depth and self._ol_depth[-1] == self._depth:
            self._ol_depth.pop()
        if tag == "ul" and self._check_depth == self._depth:
            self._check_depth = None
        self._depth -= 1

    def handle_data(self, data):
        if self._in_h2 and data.strip():
            self._phase = data.strip()[0]


def _setup_steps() -> SetupSteps:
    p = SetupSteps()
    p.feed((STARTER / "setup.html").read_text(encoding="utf-8"))
    p.close()
    return p


def _setup_names(items: list) -> list:
    """The named items, which come first, then the steps after setup."""
    named = [n for n in items if n]
    assert items[:len(named)] == named, ("a setup step after phase F", items)
    return named


def test_the_setup_page_steps_are_the_code_step_list_in_order():
    from ascender.bootstrap import steps
    p = _setup_steps()
    assert _setup_names([n for _, n in p.steps]) == list(steps.NAMES)
    # Each step sits in its own phase's section, and the rest is phase F.
    phases = {n: ph for ph, n in p.steps if n}
    assert phases == {s.name: s.phase for s in steps.STEPS}
    assert {ph for ph, n in p.steps if not n} == {"F"}


def test_the_setup_checklist_is_the_code_step_list_then_phase_f():
    from ascender.bootstrap import steps
    p = _setup_steps()
    assert _setup_names(p.checklist) == list(steps.NAMES)
    # One checklist item for each step on the page.
    assert len(p.checklist) == len(p.steps)


def test_the_setup_page_numbers_its_steps_in_one_run():
    """Each list of steps starts its count after the steps before it, and
    the lead says how many there are."""
    p = _setup_steps()
    assert p.resets and all(reset == before for reset, before in p.resets), p.resets
    lead = " ".join(_page("setup.html").prose)
    assert f"{_NUMBER_WORDS[len(p.steps)]} steps, in order" in lead, len(p.steps)


def test_the_setup_page_says_which_steps_the_bootstrap_skill_takes():
    """The skill takes setup's own steps (phases A to E), and stops before
    phase F."""
    from ascender.bootstrap import steps
    lead = " ".join(_page("setup.html").prose)
    assert f"steps 1 to {len(steps.STEPS)} (phases A to E)" in lead


def test_the_setup_page_links_the_skills_right_after_install():
    """The install step runs `skills
    link`, then the setup skill can be called by name; the skills step has
    the owner's yes, and answer 6 (~/.claude/skills only when ~/.claude is
    there)."""
    text = (STARTER / "setup.html").read_text(encoding="utf-8")
    install = text[text.index('<li data-step="install">'):text.index('<li data-step="skills">')]
    assert ".venv/bin/ascender skills link" in install
    assert "<code>/ascender-bootstrap</code> in Claude Code" in install
    assert "<code>$ascender-bootstrap</code> in Codex" in install
    skills = text[text.index('<li data-step="skills">'):text.index('<section id="b">')]
    flat = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", skills)).split())
    assert "symlink" in flat and "~/.agents/skills" in flat
    assert "~/.claude/skills when ~/.claude is there" in flat
    assert "skills link approve --digest CODE --who you --quote" in flat
    assert "skills link --dir" in flat and "npx skills remove <name> -g" in flat
    lead = text[text.index('<p class="lead">'):text.index("</section>")]
    assert "type <code>/ascender-bootstrap</code> in Claude Code" in lead


def test_the_setup_page_names_each_step_by_its_own_number():
    """Each "step N" the setup page names is that step's number on the page
    (its place in the data-step order), so adding a step can't leave an old
    number behind."""
    p = _setup_steps()
    num = {n: i + 1 for i, (_, n) in enumerate(p.steps) if n}
    text = (STARTER / "setup.html").read_text(encoding="utf-8")
    flat = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())
    named = {
        f"Once the skills are linked (step {num['skills']})": 1,
        f"# step {num['skills']}: links the skills": 1,
        f"Do steps {num['fit']} and {num['cost']} once for each pool.": 1,
        f"Do steps {num['baselines']} and {num['goals']} once for all the pools together.": 1,
        f"(the file step {num['baselines']} wrote)": 1,
        f"steps 1 to {len(num)} (phases A to E)": 1,
    }
    for phrase, n in named.items():
        assert flat.count(phrase) == n, phrase
    # No other step number: each "step N" or "steps N" is one of those above.
    found = re.findall(r"\bsteps? \d+", flat)
    expected = sum(len(re.findall(r"\bsteps? \d+", ph)) * n for ph, n in named.items())
    assert len(found) == expected, found


def test_a_setup_step_out_of_place_is_caught():
    p = SetupSteps()
    p.feed('<section><h2>A · x</h2><ol class="steps"><li data-step="install"><ul><li>n</li>'
           '</ul></li><li data-step="tools"></li></ol></section>'
           '<section><h2>F · y</h2><ol class="steps" style="counter-reset: step 3"><li></li>'
           '</ol></section><ul class="check"><li data-step="tools"></li><li></li></ul>')
    p.close()
    assert p.steps == [("A", "install"), ("A", "tools"), ("F", None)]
    assert p.resets == [(0, 0), (3, 2)]
    assert p.checklist == ["tools", None]
    with pytest.raises(AssertionError):
        _setup_names(["tools", None, "install"])
