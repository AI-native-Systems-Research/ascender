# Starting from today's data so far

Read from `ascender-bootstrap` when the owner may not want to wait for the first
finished day.

On a fresh cluster (a test cluster, say), the owner may not want to wait
for the first finished day. When status shows `fit` waiting on a finished
day and `logins` is done, ask once: "Start from today's data so far, or
wait for the first full day? Today's data gives rough checks now; they get
better as full days come in." Ask only once per session. If they choose to
wait, carry on as usual.

If they choose today's data:

1. Preview, and read nothing: `ascender record so-far --workspace <folder>`.
   It names the host, the window (the last 24 hours up to now) and the
   pools, and gives a short code. Tell the owner.
2. With the owner's yes:
   `ascender record so-far approve --workspace <folder> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`
   You pass the code with `--digest`; the owner's reply need not hold it.
   Put `approve` first, so your agent tool can ask the owner before it
   runs. Without `approve`, `--digest` reads nothing.
   It is kept apart from the days of record (`so-far/ws/`), and says how
   many hours of data each pool has. If it stops part way (Prometheus
   cannot be reached, say), the last capture is kept, and the `STOPPED`
   line says so.
   If the preview or the capture says a capture would stop, show the owner
   what it says and the commands it gives, and run them only on their yes:
   `rm -r` deletes whatever in that folder was not moved first, including a
   file it names as not a draft. Run the moves, then the preview again, and
   the `rm -r` only once the preview gives no `mv` for that folder (a move
   can fail). Then capture again (steps 1 and 2).
3. Status now counts it for `fit` and `cost`. Do them as SKILL.md says,
   with `--so-far`:
   `ascender rules onboard --workspace <folder> --pool P --so-far` and
   `ascender rules cost-draft --workspace <folder> --pool P --so-far`.
   The drafts go in `rules/drafts/onboard-<pool>-<day>-so-far/`,
   and `report.md` says how many hours it read. Point out the metrics it
   calls stuck at zero or missing: a few hours may not have had that
   traffic yet. Do `baselines` (the "none yet" file) and `goals` as usual.
4. Once a pool has all three files, capture again (steps 1 and 2, with
   the owner's yes again). This time the rules run on it. Then draft the pool's
   first baselines: `ascender rules baselines --workspace <folder> --pool P --so-far`,
   explain them (each says how many hours it came from; counts are
   scaled to a day), and put them in use on the owner's yes:
   `ascender rules baselines-adopt --workspace <folder> --pool P`, then
   `ascender rules baselines-adopt approve --workspace <folder> --pool P
   --digest <code> --who <owner-name> --quote "<…>"`.
5. Tell the owner what happens next: the files and snapshot steps still
   wait for the first finished day. After it, the daily run redrafts the
   early baselines each day (by itself if they turn on the standing rule's
   `baselines-refresh` step, else it asks in the inbox), and offers a
   refit of the checks in the inbox once full days are stored.
