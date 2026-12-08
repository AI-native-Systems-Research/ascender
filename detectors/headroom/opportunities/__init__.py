"""The five opportunity models. §4.

Every module here exposes `run(ctx)` and returns either an `Opportunity` (a
number, with its own shown work) or a `DarkEntry` (no number, ever).
`dark_instrumentation` returns a list, because it is a family of three.

This file is deliberately empty of imports. `status` must never be able to
reach a model, and §14.6 asserts that calling `status` leaves `opportunities.*`
out of sys.modules entirely. An eager re-export here would break that by
pulling in all five the moment anything touched the package.
"""
