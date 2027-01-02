"""Plain words for the owner: what each question asks, what it affects, and
what each choice does (owner, 2026-11-30: "the plans and questions use a lot
of jargon; I need simpler language and a simple explanation about what it
affects, as well as easy to understand suggestions").

Two parts:

1. Per inbox kind (and choice): fixed plain words, shown first on the page
   and in the map. The item's own text is left exactly as it is (a go card
   is locked to the byte: changing it would refuse the owner's go), and is
   folded below as "the full text". Because these words are worked out when
   the page is drawn, items written before this module get them too.

2. The plain lines of Ascender's notes (cases/<id>/guide-notes.md), which
   the agent writes (skills/ascender-tick, "Plain words" in
   skills/ascender-tick/plain-words.md):

       In short: <one or two plain sentences>
       What it affects: <what in the cluster, or who, in plain words>
       Short title: <the finding in under 8 words>
       Why it happened: <one or two plain sentences>
       What to do: <the one next step, and whether it was tested>
       How sure: <what is certain, and what is not>
       Ruled out: <one line each, can repeat>
       Not known: <one line each, can repeat>
       In plain words (<item ID>): <what that question asks, plainly>
       In a few words (<item ID>): <the question in a few words, for the list>

   The lines from "Short title" to "Not known" (issue #110) lead a finding's
   page. They live in the notes, not in the study's answer, so an approved
   answer is never changed. Any of them may be missing (older findings
   have none): the page then says it is not written yet, never a guess.

   "Ascender recommends: ..." and "Ascender's best guess: ..." are read by
   ascender.guide, as before.

Reads only. Nothing here decides anything: it only says things more simply.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional

#: A generic plain line for a choice, by its name, when the kind gives none.
CHOICE_DEFAULT = {
    "go": "Yes, go ahead",
    "no": "No",
    "say": "Something else: write what you want in the note",
    "wait": "Not yet: Ascender looks again tomorrow",
    "approve": "Yes, approve it",
    "reject": "No, throw it away",
    "skip": "Skip it",
}

#: Per kind: what it asks (`ask`), what it affects (`affects`), and each
#: choice in plain words. `{pool}`, `{day}` and `{finding}` are filled in
#: from the item; a missing one reads as "this pool", "that day", "this
#: finding".
KINDS: dict[str, dict[str, Any]] = {
    # ---- gos (approval cards) ----
    "plan-approval": {
        "ask": "Ascender wrote a plan for how to check {finding}. Is the plan OK?",
        "affects": "Nothing in your cluster. Approving the plan starts nothing by itself; "
                   "anything that costs money still asks you first.",
        "choices": {"go": "Yes, the plan is fine", "rework": "Change it: say what in the note",
                    "deny": "No, stop working on this finding"}},
    "cluster-change": {
        "ask": "Change Ascender's settings file (cluster.yaml) as drafted? The card shows "
               "the edit, why, and what it widens.",
        "affects": "What Ascender watches and reads each day. Your cluster is not changed. A "
                   "new namespace means new daily reads, so it is your call (A6, A7).",
        "choices": {"go": "Yes, make the change (the old file is kept as a dated copy)",
                    "no": "No, keep cluster.yaml as it is"}},
    "launch-approval": {
        "ask": "Ascender wants to run a test for {finding}. Run it?",
        "affects": "It uses the simulator (or another tool) and may cost money. It does not "
                   "touch your live cluster.",
        "choices": {"go": "Yes, run it"}},
    "rung3-approval": {
        "ask": "Ascender wants to send a test for {finding} to your test cluster. Send it?",
        "affects": "Your test cluster: someone runs the test there. Your live cluster is not "
                   "touched.",
        "choices": {"go": "Yes, send it", "no": "No"}},
    "draft-approval": {
        "ask": "Ascender finished studying {finding} and wrote up what it found. Do you "
               "accept the write-up?",
        "affects": "Nothing in your cluster. Accepting it lets Ascender decide what (if "
                   "anything) should be done next.",
        "choices": {"go": "Yes, accept it", "no": "No, it is not good enough"}},
    "issue-approval": {
        "ask": "Ascender wrote a GitHub issue about {finding}. File it?",
        "affects": "It posts the issue in public on GitHub, where others can see it.",
        "choices": {"go": "Yes, file it", "no": "No, don't file it"}},
    # ---- questions ----
    "blind-spot": {
        "ask": "Ascender needs a fact it could not find in the data it saves: {subject}.",
        "affects": "{finding} waits until it has this fact.",
        "choices": {"supply": "I know it: give the value",
                    "unknown": "Nobody knows it: Ascender stops asking until something "
                               "changes, or ends the finding as \"can't tell\""}},
    "try-again": {
        "ask": "Ascender's study of {finding} could not answer the question. Do you know "
               "what is missing, should Ascender try again, or should it stop here?",
        "affects": "{finding} waits until you choose. Trying again asks for your go again "
                   "before anything runs.",
        "choices": {"supply": "I know what is missing: give it, and Ascender decides again",
                    "try-again": "Try again: study it again (you may say how)",
                    "end": "Stop here: end the finding as \"can't tell\""}},
    "staleness": {
        "ask": "Something changed in the cluster on {day}, so Ascender's saved data for "
               "{finding} may be out of date. Ascender paused it. What should happen?",
        "affects": "Only {finding}. Nothing in the cluster was stopped or changed.",
        "choices": {"close-resolved": "The change fixed the problem: close the finding",
                    "re-baseline": "Start the study again using the newest data",
                    "keep-going": "The change doesn't matter here: carry on as before",
                    "new-finding": "End this finding and start a new one on the newest "
                                   "data, keeping its question and its answer to start "
                                   "from"}},
    "grouping-unsure": {
        "ask": "Ascender saw some warning signs on pool {pool} and is not sure whether they "
               "are one problem or several.",
        "affects": "Only how the warning signs are sorted into findings. Nothing else.",
        "choices": {"one-case": "They are one problem: put them together",
                    "separate": "They are different problems: keep them apart",
                    "watch-only": "Neither: open no finding, just keep watching"}},
    "which-case": {
        "ask": "Ascender saw a warning sign on pool {pool}. Which finding does it belong to?",
        "affects": "Only how the warning signs are sorted into findings.",
        "choices": {}},
    "merge-offer": {
        "ask": "Two findings look like they have the same cause. Are they really one problem?",
        "affects": "Only how the findings are sorted. Nothing in the cluster.",
        "choices": {"merge": "Yes, one problem: join them",
                    "keep-apart": "No, two problems: keep both"}},
    "change-recheck": {
        # an item from before the change watch (2026-12-02); newer ones:
        # CHANGE_RECHECK_ASK
        "ask": "A finding that was closed may be touched by a change in the cluster on {day}. "
               "Ascender reopened it. Keep it open?",
        "affects": "Only {finding}.",
        "choices": {"keep-open": "Yes, look at it again",
                    "close-again": "No, the change doesn't touch it: close it again"}},
    "metric-change": {
        "ask": "The names of some measurements, or the llm-d or vLLM version, changed on "
               "{day}. Ascender's checks may need updating to match.",
        "affects": "Ascender's daily checks. If they are not updated, some checks may stop "
                   "working or give wrong answers.",
        "choices": {"approve": "Update the checks: Ascender writes the new settings into "
                               "rules/fitted.yaml, keeping the ones you changed",
                    "ignore": "Keep the checks as they are"}},
    "pool-change": {
        "ask": "Ascender noticed something about how pools are set up on {day} that does not "
               "match its settings file.",
        "affects": "What Ascender watches each day. Your cluster is not changed. Ascender "
                   "makes the changes it can tell by itself; this one it could not, so your "
                   "answer makes the edit to its settings file (cluster.yaml) at once, and "
                   "keeps a dated copy of the old file.",
        "choices": {"declare": "Start watching it: add it to the settings file (name a pool "
                               "in the value to add it to that pool)",
                    "not-watched": "Leave it out: don't watch it",
                    "fix": "The settings file is wrong: make the fix you name in the value "
                           "(the card shows its form)",
                    "retire": "It is gone: take it out of the settings file",
                    "active-active": "These routers serve together on purpose: record that in "
                                     "the settings file",
                    "add": "It is one of the pool's routers now: add it to the settings file"}},
    "epp-rollout": {
        "ask": "Pool {pool} started sending its traffic through a different router (EPP) on "
               "{day}. Is the new router the main one now?",
        "affects": "Ascender's checks of the router. Until you answer, days with traffic on "
                   "both routers may be hard to read.",
        "choices": {"confirm-epp": "Yes, it is the main router now",
                    "active-active": "These routers serve together on purpose: keep them all",
                    "wait": "Not yet: look again tomorrow"}},
    "traffic-stop": {
        "ask": "Ascender stopped checking pool {pool}'s router (EPP) on {day}, because the "
               "traffic did not go where its settings say. Which router is the main one?",
        "affects": "Router checks for pool {pool} are off until this is answered.",
        "choices": {"confirm-epp": "The router I name in the note is the main one now",
                    "wait": "Keep the checks off: look again tomorrow"}},
    "code-review": {
        "ask": "Pool {pool} got a new software version on {day}. Ascender wants to read what "
               "changed in the code, but can't get the new version's code.",
        "affects": "Only this code review. Without it, Ascender won't know if the new version "
                   "fixes or breaks anything it found.",
        "choices": {"fetched": "I downloaded the code myself: look again",
                    "supplied": "I know the version: give it as the value",
                    "skip": "Don't review this version",
                    "noted": "Keep the review as a note",
                    "open-case": "It shows a problem: I will open a finding",
                    "ignore": "Nothing in it matters"}},
    "hand-score": {
        "ask": "Please score Ascender's answer for {finding}, using the table in its "
               "hand-score.md file.",
        "affects": "Only how Ascender's answers are graded.",
        "choices": {"scored": "I filled in the table"}},
    "fact-approval": {
        "ask": "Ascender wrote down a fact it learned. Should it keep the fact and use it "
               "later?",
        "affects": "Later work: Ascender (and other agents) will rely on this fact.",
        "choices": {"approve": "Yes, keep it", "reject": "No, it is wrong or not useful"}},
    "rule-approval": {
        "ask": "Ascender wrote a new daily check (a rule). Should it start using it?",
        "affects": "Ascender's daily checks: it would start looking for this every day.",
        "choices": {"approve": "Yes, use it", "reject": "No, don't use it"}},
    "rule-change": {
        "ask": "Change how one daily check (a rule) works for {pool}: turn it on or off, or "
               "move its alert levels?",
        "affects": "Ascender's daily checks for {pool}: what this rule warns about from the "
                   "next daily run.",
        "choices": {"approve": "Yes, make the change", "reject": "No, keep the rule as it is"}},
    "rule-promotion": {
        "ask": "Should this check be shared with every cluster, not just this one?",
        "affects": "The shared library of checks that other clusters use.",
        "choices": {"approve": "Yes, share it", "decline": "No, keep it for this cluster"}},
    "handoff": {
        "ask": "Ascender handed a suggested change for {finding} to the people who run the "
               "cluster. Has it gone live?",
        "affects": "Only when Ascender checks whether the change helped.",
        "choices": {"shipped": "Yes, it is live: give the day it went live",
                    "approved": "It was passed on but is not live yet",
                    "rejected": "We won't make this change: say why in the note"}},
    "follow-up": {
        "ask": "A change for {finding} went live. Did it help?",
        "affects": "Only {finding}: whether it is done or needs more work.",
        "choices": {"held": "Yes, it helped and nothing got worse",
                    "not-held": "No, it didn't help, or it made something worse",
                    "check-again": "Too early: give a day to check again"}},
    "rung3-results": {
        "ask": "Are the results of the test on your test cluster ready for {finding}?",
        "affects": "Only {finding}.",
        "choices": {"ready": "Yes: give the folder they are in",
                    "abandon": "No results will come: carry on without them"}},
    "due": {
        "ask": "Something planned for {finding} is due now.",
        "affects": "Only {finding}.",
        "choices": {"run": "Do it in the next session", "later": "Later: give a date in the note"}},
    "goal-not-known": {
        "ask": "Ascender can't tell whether one of your goals was met on {day}.",
        "affects": "That goal shows as \"not known\" until this is fixed.",
        "choices": {}},
    "setup": {
        "ask": "Ascender can't do a step until something on this machine, or in its access, "
               "is fixed (a key, a tool or a login). The item says what, and how to fix it. "
               "There is nothing to decide.",
        "affects": "The findings the item lists wait until it is fixed. They go on by "
                   "themselves once Ascender's check says it works.",
        "choices": {"fixed": "I fixed it: check again now"}},
    "early-refit": {
        "ask": "A pool's daily checks were set up from very little data. Now there are full "
               "days. Re-tune them?",
        "affects": "Which of the pool's daily checks are on, and their levels.",
        "choices": {"refit": "Yes, re-tune the checks: Ascender writes them into "
                             "rules/fitted.yaml, keeping the ones you changed",
                    "keep": "No, keep the checks as they are"}},
    "pool-onboarding": {
        "ask": "A pool joined after setup. Ascender drafted its daily checks and cost "
               "model from its stored days. The item says what is left for you.",
        "affects": "The pool runs no daily check until it is set up. Other pools are "
                   "not affected.",
        "choices": {"adopt": "Yes, put the drafted checks in use: Ascender writes them "
                             "into rules/fitted.yaml",
                    "later": "Not now: leave the pool's checks off"}},
    "no-effect": {
        "ask": "A finding on pool {pool} links to none of your goals, so nothing you care "
               "about seems touched. What is it about?",
        "affects": "Only {finding}. Ascender does not test it until it has a goal.",
        "choices": {"goal": "One of the pool's goals: name it",
                    "add-goal": "A goal the pool does not have yet: add it first",
                    "close": "Nothing: close the finding"}},
    "waste-goal": {
        "ask": "Some warning signs on pool {pool} are about waste (servers or work that are "
               "not needed). Is waste a goal for this pool?",
        "affects": "The pool's waste warning signs wait until you answer. Your answer is "
                   "drafted as a goal change, which you approve with its short code.",
        "choices": {"yes": "Yes: list the waste Ascender finds on this pool",
                    "no": "No: waste warning signs on this pool open no finding"}},
    "checks-review": {
        "ask": "Six checks start only watching. Which of them should open findings? The item "
               "shows what each one found in the last week.",
        "affects": "Which checks open findings, on every pool.",
        "choices": {"keep": "Leave each check as it is now",
                    "all-on": "Turn all six on",
                    "pick": "Turn on only the ones I list"}},
    "rule-lint": {
        "ask": "One of the daily checks (a rule) was left out, because its rule file fails "
               "the lint. The item names the rule, the error and the pools. There is "
               "nothing to decide.",
        "affects": "That rule asks nothing on those pools. Their other rules still run. The "
                   "item closes by itself once the rule lints clean.",
        "choices": {"wait": "Nothing to choose: the item closes by itself"}},
    "baselines-update": {
        "ask": "A pool's baselines (what a typical day looks like) are still early. A new "
               "day of data gives a better guess. Use it?",
        "affects": "How far from typical a day must be before Ascender warns.",
        "choices": {"approve": "Yes, use the new baselines (any you edited are kept)",
                    "skip": "No, keep them as they are for now"}},
    "objective-change": {
        "ask": "Your goals changed. Should Ascender re-tune its daily checks to match?",
        "affects": "Ascender's daily checks and which findings come first.",
        "choices": {"refit": "Yes, re-tune the checks: Ascender writes them into "
                             "rules/fitted.yaml, keeping the ones you changed",
                    "keep": "No, the checks still fit the new goals"}},
}

#: What a pool-change item is about, by the first words of its title.
POOL_CHANGE_ASK = {
    "possible new pool": "Ascender found what looks like a new pool on {day} that it does not "
                         "watch yet. Should it watch it?",
    "unmapped epp": "Ascender found a router (EPP) on {day} that its settings don't link to "
                    "any pool.",
    "epp reports other": "A router (EPP) on {day} says it serves a different pool than "
                         "Ascender's settings say.",
    "server in no pool": "Ascender found model servers on {day} that belong to no pool in its "
                         "settings.",
    "server in two pools": "Some model servers on {day} match two pools in Ascender's "
                           "settings.",
    "servers undeclared ns": "Ascender found model servers on {day} in a place (namespace) it "
                             "does not watch yet. Should it watch them?",
    "pool no servers": "Pool {pool} had no model servers on {day}. Is the pool gone?",
    "epps together": "Pool {pool}'s routers (EPPs) have shared its traffic for 3 days in a "
                     "row, up to {day}. Do they serve together on purpose?",
    "router joined": "A router (EPP) not in Ascender's settings carried some of pool {pool}'s "
                     "traffic on {day}. Is it one of the pool's routers now?",
    "router left": "One of pool {pool}'s routers (EPPs) carried no traffic on {day}. Is it "
                   "gone?",
}

#: What a change-recheck item says, by words in its title (the change watch,
#: ascender.changes.watch; run.py writes these titles). An item whose title
#: has none of them is from before the watch, and keeps the kind's own words.
CHANGE_RECHECK_ASK = {
    "its flags moved after a change": "A change in the cluster changed something a closed "
        "finding depends on, and afterwards its warning signs came back or got worse. "
        "Ascender reopened it on {day}. Keep it open?",
    "could not be read after a change": "A change in the cluster changed something a closed "
        "finding depends on, and afterwards Ascender could not read its warning signs. It "
        "reopened it on {day}. Keep it open?",
    "named something it depends on": "A change in the cluster changed something a closed "
        "finding depends on. The finding has no warning signs to watch, so Ascender reopened "
        "it on {day}. Keep it open?",
}

#: Words used in a blind spot's key, by its prefix.
_KEY_SUBJECT = {
    "commit": "which version of {name} (its git commit) the pool was running",
    "clone": "where the code of {name} is on this machine",
    "fetch": "the code of {name}, which Ascender could not download",
}
_BLIND_TITLE = re.compile(r"a value this finding needs:\s*(\S+)\s*$", re.I)
_FINDING_TITLE = re.compile(r'^Finding "(.+?)" \(')
#: The agent's own question, in a grouping item ("Its question: ...").
_ITS_QUESTION = re.compile(r"^Its question:\s*(.+)$", re.M)

#: The notes' plain lines (a leading "- " or "**" is allowed, as for the
#: "Ascender recommends" line).
_LEAD = r"^\s*(?:[-*]\s+)?(?:\*\*)?"
_SHORT = re.compile(_LEAD + r"in short(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.I)
_AFFECTS = re.compile(_LEAD + r"what it affects(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.I)
_ITEM_PLAIN = re.compile(_LEAD + r"in plain words\s*\(([^)]*)\)(?:\*\*)?\s*:\s*(?:\*\*)?"
                         r"\s*(.+?)\s*$", re.I)
#: A question in a few words, for its row in the inbox list (owner,
#: 2026-12-02: "a brief list of items that need my attention").
_ITEM_FEW = re.compile(_LEAD + r"in a few words\s*\(([^)]*)\)(?:\*\*)?\s*:\s*(?:\*\*)?"
                       r"\s*(.+?)\s*$", re.I)
#: The lines that lead a finding's page (issue #110). The first four are
#: one line each (the first one written wins); the last two can repeat.
_TITLE = re.compile(_LEAD + r"short title(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.I)
_WHY = re.compile(_LEAD + r"why it happened(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.I)
_TODO = re.compile(_LEAD + r"what to do(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.I)
_SURE = re.compile(_LEAD + r"how sure(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.I)
_RULED_OUT = re.compile(_LEAD + r"ruled out(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.I)
_NOT_KNOWN = re.compile(_LEAD + r"not known(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.I)
PLAIN_LINES = (_SHORT, _AFFECTS, _ITEM_PLAIN, _ITEM_FEW, _TITLE, _WHY, _TODO, _SURE,
               _RULED_OUT, _NOT_KNOWN)
#: What each kind needs from the owner, as one word for the inbox list's
#: tag (and the colour it gets there). A kind not named here is "Answer".
NEED_TAG = {
    **{k: "Your go" for k in ("plan-approval", "launch-approval", "draft-approval",
                              "issue-approval", "rung3-approval", "cluster-change")},
    **{k: "Approve" for k in ("fact-approval", "rule-approval", "rule-promotion",
                              "rule-change", "baselines-update")},
    **{k: "Choose" for k in ("staleness", "merge-offer", "which-case", "grouping-unsure",
                             "try-again")},
    **{k: "Check" for k in ("change-recheck", "metric-change", "pool-change", "epp-rollout",
                            "follow-up", "code-review", "objective-change", "due",
                            "early-refit", "pool-onboarding")},
    "checks-review": "Choose",
    "no-effect": "Choose", "waste-goal": "Choose",
    "rule-lint": "Check",
    **{k: "Tell" for k in ("blind-spot", "traffic-stop", "goal-not-known", "rung3-results",
                           "hand-score")},
    "handoff": "Pass on",
    "setup": "Fix",
}
NO_SHORT = "Ascender has not written a short summary yet. It does on its next run."
#: A lead line of a finding's page that the notes do not give yet.
NOT_WRITTEN = "not written yet"
#: An older finding, with none of the lines "Why it happened", "What to do"
#: and "How sure".
NO_LEAD_LINES = ("Ascender has not written why it happened, what to do or how sure it "
                 "is yet. The full answer and the notes are below.")


def _fill(text: str, *, pool: Any, day: Any, finding: Any, subject: Any = None) -> str:
    return (text.replace("{pool}", str(pool or "this pool"))
            .replace("{day}", str(day or "that day"))
            .replace("{finding}", f'"{finding}"' if finding else "this finding")
            .replace("{subject}", str(subject or "a value it needs")))


def _subject(key: str) -> str:
    prefix, _, name = key.partition(":")
    words = _KEY_SUBJECT.get(prefix.lower())
    if words and name:
        return words.replace("{name}", name)
    return f"\"{key}\""


def finding_title(item_title: str) -> Optional[str]:
    """The finding's title from an item's heading (`Finding "T" (ID): ...`)."""
    m = _FINDING_TITLE.match(item_title or "")
    return m.group(1) if m else None


def choice_words(kind: Any, choice: str) -> str:
    """One choice in plain words ("" when there are none for it)."""
    c = str(choice)
    if c.startswith("attach:"):
        return f"It belongs to finding {c.split(':', 1)[1]}"
    return (KINDS.get(str(kind or ""), {}).get("choices", {}).get(c)
            or CHOICE_DEFAULT.get(c, ""))


def item_plain(item: Mapping[str, Any], words: str = "", *,
               finding: Optional[str] = None) -> dict[str, Any]:
    """An item in plain words: {"ask", "affects", "choices": [{"choice",
    "plain"}]}. `words` is the item's own text (for the bits only it holds:
    a blind spot's key, the agent's own grouping question). `finding` is the
    finding's title, when known."""
    kind = str(item.get("kind") or "")
    spec = KINDS.get(kind, {})
    heading = next((l[2:].strip() for l in words.splitlines() if l.startswith("# ")), "")
    finding = finding or finding_title(heading)
    pool, day = item.get("pool_id"), item.get("day")
    ask = spec.get("ask") or "Ascender has a question for you."
    subject = None
    if kind == "blind-spot":
        m = _BLIND_TITLE.search(heading)
        subject = _subject(m.group(1)) if m else None
    if kind == "pool-change":
        sub = heading.split(":", 1)[0].strip().lower()
        ask = POOL_CHANGE_ASK.get(sub, ask)
    if kind == "change-recheck":
        said = heading.rsplit("Reopened:", 1)[-1] if "Reopened:" in heading else ""
        ask = next((v for k, v in CHANGE_RECHECK_ASK.items() if k in said), ask)
    ask = _fill(ask, pool=pool, day=day, finding=finding, subject=subject)
    if kind == "grouping-unsure":
        m = _ITS_QUESTION.search(words)
        if m:
            ask += " Its question: " + m.group(1).strip()
    affects = _fill(spec.get("affects") or "", pool=pool, day=day, finding=finding)
    choices = [str(c) for c in item.get("choices") or []]
    return {"ask": ask, "affects": affects or None,
            "choices": [{"choice": c, "plain": choice_words(kind, c)} for c in choices]}


def _match(notes: Optional[Mapping[str, Any]], rx: re.Pattern) -> Optional[str]:
    for line in str((notes or {}).get("text") or "").splitlines():
        m = rx.match(line)
        if m and m.group(m.lastindex).strip(" *"):
            return m.group(m.lastindex).strip(" *")
    return None


def _all(notes: Optional[Mapping[str, Any]], rx: re.Pattern) -> list[str]:
    out = []
    for line in str((notes or {}).get("text") or "").splitlines():
        m = rx.match(line)
        if m and m.group(m.lastindex).strip(" *"):
            out.append(m.group(m.lastindex).strip(" *"))
    return out


def notes_plain(notes: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """The finding's plain summary from Ascender's notes: {"short",
    "affects", "title", "why", "todo", "sure"} (each None when the notes
    don't give it) and {"ruled_out", "not_known"} (lists, [] when none).
    Never made up."""
    return {"short": _match(notes, _SHORT), "affects": _match(notes, _AFFECTS),
            "title": _match(notes, _TITLE), "why": _match(notes, _WHY),
            "todo": _match(notes, _TODO), "sure": _match(notes, _SURE),
            "ruled_out": _all(notes, _RULED_OUT), "not_known": _all(notes, _NOT_KNOWN)}


def item_note(notes: Optional[Mapping[str, Any]], item_id: str) -> Optional[str]:
    """The notes' own plain words for one question ("In plain words (ID):
    ..."), or None."""
    for line in str((notes or {}).get("text") or "").splitlines():
        m = _ITEM_PLAIN.match(line)
        if m and m.group(1).strip() == item_id and m.group(2).strip(" *"):
            return m.group(2).strip(" *")
    return None


def item_few(notes: Optional[Mapping[str, Any]], item_id: str) -> Optional[str]:
    """The notes' question in a few words ("In a few words (ID): ..."), for
    the item's row in the inbox list, or None."""
    for line in str((notes or {}).get("text") or "").splitlines():
        m = _ITEM_FEW.match(line)
        if m and m.group(1).strip() == item_id and m.group(2).strip(" *"):
            return m.group(2).strip(" *")
    return None


#: The plain lines read once (the first one written wins); the rest may
#: repeat, so every one of them is shown on its own.
_ONCE = (_SHORT, _AFFECTS, _TITLE, _WHY, _TODO, _SURE)


def _shown(line: str, rx: re.Pattern) -> bool:
    m = rx.match(line)
    return bool(m and m.group(m.lastindex).strip(" *"))


def notes_details(text: Any) -> str:
    """The notes without the plain lines that are shown on their own,
    first, with the blank lines that leaves tidied. A line kept nowhere else
    stays: a heading with nothing after it ("**What to do:**" over a list),
    and a second line of a kind read once."""
    keep, seen = [], set()
    for line in str(text or "").splitlines():
        rx = next((r for r in PLAIN_LINES if _shown(line, r)), None)
        if rx is None or (rx in _ONCE and rx in seen):
            keep.append(line)
            continue
        seen.add(rx)
    out = "\n".join(keep).strip("\n")
    return re.sub(r"\n{3,}", "\n\n", out)


#: The plan's own plain section (skills/investigation/assets/plan.md.tmpl).
PLAN_HEADING = "## in plain words"
_EMPTY_BULLET = re.compile(r"^-\s*(\*\*[^*]+\*\*)?\s*$")


def plan_plain(text: Any, limit: int = 6) -> list[str]:
    """The lines of a plan's "## In plain words" section (comments and empty
    bullets left out), at most `limit`; [] when it has none."""
    out: list[str] = []
    inside, in_comment = False, False
    for line in str(text or "").splitlines():
        s = line.strip()
        if s.startswith("## "):
            if inside:
                break
            inside = s.lower() == PLAN_HEADING
            continue
        if not inside:
            continue
        if in_comment or s.startswith("<!--"):
            in_comment = "-->" not in s
            continue
        if not s or _EMPTY_BULLET.match(s):
            continue
        out.append(re.sub(r"\*\*([^*]+)\*\*", r"\1", s.lstrip("- ").strip()))
        if len(out) >= limit:
            break
    return out
