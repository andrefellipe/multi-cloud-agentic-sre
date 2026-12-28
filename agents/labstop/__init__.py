"""The lab stop job (u3): each hour it stops the idle lab, and at the nightly time any running lab.

- :mod:`agents.labstop.model`: what the job reads and the run record it writes
  (LOD-2, LSC-4);
- :mod:`agents.labstop.client`: its one client of Azure, with exactly the ten
  operations of LSD-10;
- :mod:`agents.labstop.decision`: W4's table (BR3.1 to BR3.4) and the nightly stop
  owed (LSC-2, LRD-1), as pure functions;
- :mod:`agents.labstop.run`: one run, from the fresh reads to the record and the
  event (LRD-1, LRD-2, LRD-8).

The timer that runs it is ``agents/functions/labstop/function_app.py``.
"""
