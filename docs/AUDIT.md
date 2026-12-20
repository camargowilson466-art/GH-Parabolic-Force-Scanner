# Local code audit (20 December 2026)

Source supplied: `GH_Fuerza_Parabolica_EF_Confirmacion_Spot_Futuros.zip` (115 entries).

- All included source files passed Python syntax compilation.
- Original project suite: 219 tests executed, 3 skipped, all remaining reported successful under Python 3.13 + Linux virtual display (`xvfb-run`).
- Some Tkinter cleanup callbacks logged `invalid command name` when test widgets were torn down. No test failures were reported, but this merits investigation before production distribution.
- The public edition excludes historical demo-order modules and associated data, simulated trade result datasets, and obsolete documentation.
- There is no claim of external live-market integration acceptance testing; order book/forecast behavior must be validated on the target Windows machine and live market feeds.
- No static review guarantees absence of every security vulnerability.

## Changes from full source

1. Removed the `arcana_blackbox.install()` call in `GH_Parabolico_V10_FER.pyw` startup. This avoids importing old Demo order modules from the public edition; black-box tracing is not available in this edition.
2. Kept only modules imported by the active scanner or needed for read-only analytical workflows.
3. Omitted legacy demo trading modules, offline result data, executable experiments and obsolete documentation.
4. Added English portfolio documentation, dependency lists and CI configuration.
