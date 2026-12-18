"""The rig testing tasks: alhazen's own tasks for checking that a rig works.

Six tests, each a real task (``alhazen.rigtests.tasks``) whose run is read back
by ``alhazen.rigtests.analysis`` into a report of checks
(``alhazen.rigtests.report``). ``alhazen rig-test`` runs them; docs/rig-tests.md
says what each one claims and what it cannot.
"""

from alhazen.rigtests.tasks import TASKS

__all__ = ["TASKS"]
