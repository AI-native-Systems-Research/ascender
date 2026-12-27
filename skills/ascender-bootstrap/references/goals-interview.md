# Asking a pool's goal questions

Read from `ascender-bootstrap`, step 2 of the goals step, while you ask the
owner one pool's questions.

Ask the questions one at a time, in the owner's words. Never answer one for
them. Offer no default the command does not give.

- Priorities: the owner may name only the ones that matter to them.
  `objective draft` puts the rest after them, in the order the question
  states. Read the full order back.
- Which changes a finding may propose is not asked: it is config and code
  (`changes_allowed: [config, code]`) unless the owner says otherwise.
- The starter goals: offer them only when the owner asks ("I don't know",
  "what do you suggest"), or clearly has no view. Say that each one is a
  starting point, not a target from their data. Go through them one at a
  time: the owner accepts, edits or drops each. Use the metric strings
  exactly as the command prints them. If it says the router does not send
  the EPP's time to first token, use the vLLM one it names instead, and say
  that one can't be split by band. If it says that is not known yet (no day
  stored, as on day one), tell the owner, and that status notes it once
  days are stored.
- Waste: suggest it for a pool only when the owner ranks cost first or
  second, or names GPU spend. Say what it is: a goal with no number, always
  the lowest, where Ascender lists the waste it finds; the owner may set a
  limit later, or never. The owner says yes or no; never take silence as
  either. With a yes, write `waste: {state: "on"}` for the pool and ask two
  things: may the number of servers change (`servers: may-change`, the
  default, or `fixed`), and do they keep spare servers for a role
  (`keep_spare: 0`, the default, or per role, such as `{prefill: 1}`).
  With a no, write `waste: {state: "off", by: <their name>, at: <the day>}`.
  Not suggested: leave the key out. `objective questions` prints the same.
- Ascender can't check a GPU use figure or a cost in money. If the owner
  names one, say so, and offer waste instead.
