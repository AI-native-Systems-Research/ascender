"""First-time setup, phases A to E of docs/starter/setup.html.

    steps.py    the one list of setup steps: names, order, phase, who does it.
                Phase A: tools, install, then skills (every skill linked
                from the clone, by `ascender skills link`,
                ascender/skill_links.py)
    status.py   `ascender bootstrap status`: where setup stands (read-only, offline)
    guard.py    the guard rules an agent host keeps (setup step C), and
                `ascender bootstrap guard`, which writes them on the owner's yes
    files.py    `ascender bootstrap files`: step D's recording.yaml, repos.yaml and
                collect.yaml, drafted, then written on the owner's yes
    baselines.py `ascender bootstrap baselines`: step E's first baselines file for
                each pool ("none yet"), written on the owner's yes
    cli.py      the `ascender bootstrap` commands

The skill skills/ascender-bootstrap/SKILL.md, the status command and the
checklist in setup.html all follow `steps.STEPS`.
"""
