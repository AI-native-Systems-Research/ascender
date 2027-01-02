# Taking the owner's yes

Most setup yeses no longer need the owner to paste the short code
(issue #418). You pass the code yourself, with `--digest`. Ascender still
checks it, so the yes fits only the draft you showed. The owner just says
yes in their own words.

## The commands this covers

`skills link` and `skills unlink`, `bootstrap guard` (the write and
`--owner-set-up`), `cluster discover approve`, `cluster change approve`,
`bootstrap files approve`, `rules adopt`, `bootstrap baselines`,
`rules baselines-adopt`, `objective confirm`, `bootstrap cost`,
`record so-far` (today's data so far, `references/so-far.md`), and the
fast path's `fast start` and `fast approve`.

These keep the code in the owner's reply, as before:

- The standing rule (`references/standing-rule.md`). It gives you new
  powers.
- Every go card in the inbox, `cluster-change` cards too, and every
  launch go. Follow `ascender-inbox` for those.

## How to take it

1. Show the draft, as the step says.
2. Ask one clear yes or no question that names it, such as "Write this
   cluster.yaml?" or "Confirm these goals for every pool?"
3. Wait for the owner's own reply in this chat.
4. Only a clear yes to that question is a yes. Silence, a question, a
   vague reply ("ok, maybe"), or a yes to something earlier is not. If
   you can't tell, ask again.
5. Run the command with `--digest <the code the preview printed>`,
   `--who <the owner's name>` and `--quote "<their reply, word for
   word>"`. Never put words in their reply that they did not write.
6. If the draft changed since you showed it, the command refuses. Show
   the new draft and ask again.

A reply that holds the code still works. The event records which kind of
yes it was (`reply_has_code`).

## The yes has its own command

For `skills link`, `skills unlink`, `rules adopt`, `rules baselines-adopt`,
`bootstrap baselines` and `bootstrap cost`, the yes is the preview's
command with `approve` right after it, such as
`ascender bootstrap cost approve --pool P ...`. Put `approve` first, before
any option, so your agent tool sees the yes in the command's first words
and can ask the owner before it runs. The old form, `--write` (or
`--digest` on the preview), writes nothing: it stops and names the new
command.

`record so-far` works the same way: its yes is
`ascender record so-far approve --digest <code> ...`. Without `approve`,
`--digest` reads nothing.

## The warning

After each of these yeses, the command prints:

> Ascender can't tell whether your agent tool asked you before this ran.
> If you saw no prompt, this yes rests on the agent's honesty.

Show it to the owner the first time in a session, not after every yes.
It is true: Ascender checks the version, the owner's name and their
words, and refuses in an unattended session. It can't see whether a
person clicked anything.
