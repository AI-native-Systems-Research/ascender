# Setup notes and the setup report

Read from `ascender-bootstrap` each time you do a step outside Ascender's
commands, at every stop, and at the end.

Setup can take hours and several sessions. What you did off the normal
path must not live only in this chat: the owner, a teammate or the next
session can't see it there.

## Add a note

Each time you do something outside Ascender's commands, add a note when
you do it. For example: the owner edited a file by hand, a folder was moved
aside, a day was dropped, a workaround was put in place.

    ascender bootstrap note add --workspace <folder> --text "<what was done, and why>"

- One or two plain sentences. Never put a token, a password or any other
  secret in it: a note that looks like a secret is refused.
- The same text again, while its note is open, writes nothing.
- A note does not make a hand edit allowed. The owner's files are still
  written only through Ascender's commands.
- When what the note says is undone, or no longer holds, close it with the
  ID that `note add` printed:

      ascender bootstrap note close <note-id> --workspace <folder> --why "<why>"

## Run the report

At every stop (step 5 of the loop), run:

    ascender bootstrap report --workspace <folder>

Tell the owner, in plain words, what is under "Needs you", "Not the normal
path" and "Still in force". A line that starts "the agent said" is a note:
it was not checked. When the report names a file under "Could not read",
say so.

The report also checks the owner's files (`cluster.yaml`, `objective.yaml`,
`rules/fitted.yaml` and the rest) against the hashes Ascender's commands
log when they write one. A file changed since Ascender last wrote it is
under "Not the normal path" as edited by hand. A file no event names is
under "To watch". Tell the owner about each one; do not change the file.

`ascender bootstrap status` adds one line when the records show something
off the normal path, with the count and this command.

At the end, when setup is done, run it with `--write` too. It saves
`bootstrap/setup-report.md` in the workspace, for the owner and the next
session. It sends nothing.
