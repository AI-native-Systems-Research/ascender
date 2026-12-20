# Setting up BLIS, the simulator

Read from `ascender-bootstrap` once the `install` step is done.

BLIS is not a setup step: setup can finish without it. But studies are
planned right after setup, and until BLIS is ready every study plan rules
out a simulator run. So set it up now, by default, not only when the owner
asks for simulator runs.

`ascender bootstrap status --workspace <folder> --json` has a `blis` part
(and a `BLIS (simulator runs)` line in its words). Its `state`:

- `ready`: the pinned binary passes the pin check and its facts are made.
  Nothing to do.
- `make facts`: the binary is right, but `blis-facts.json` is missing or
  came from another binary. Run `ascender sim facts` yourself. It runs
  only the pinned binary, on this machine, reaches no network and takes
  seconds. No yes is needed. Then run status again.
- `install`: no `blis_apparatus_root` in the machine config, no binary
  there, or a binary that is not the pinned one. Offer `how` (`ascender
  sim install`, `--redo` for a wrong binary, `--root DIR` with no root)
  as the next step, not as an extra. It needs Go and the network and
  builds code, so run it only on the owner's yes. It runs `sim facts`
  itself when it ends. If it prints a `blis_apparatus_root` line, that
  line is the owner's to add to the machine config it names. If it prints
  a lock line, that line is theirs to add in a pull request.

If the owner says no to the install, or Go is not there, say what it
means once: no simulator run can be planned until BLIS is ready, and
running this skill again offers it again. Don't ask again this session;
go on with the other steps. Status keeps showing why BLIS is not ready.
