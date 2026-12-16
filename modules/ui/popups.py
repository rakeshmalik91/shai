"""Environment gate for suppressing GUI popups (e.g. during tests).

Mirrors the ``SHAI_NO_SOUND`` gate in :mod:`modules.ui.speech`: when
``SHAI_NO_POPUPS`` is set to a truthy value, modal dialogs, message boxes,
file dialogs, popout windows, and tooltips are suppressed so automated
test runs never block on (or flash) a popup.  ``test/run_tests.py``
enables it via ``--no-popups``.
"""

from __future__ import annotations

import os

NO_POPUPS_ENV_VAR = "SHAI_NO_POPUPS"
_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})


def is_popups_disabled() -> bool:
    """Return True when ``SHAI_NO_POPUPS`` requests popup suppression."""
    return os.environ.get(NO_POPUPS_ENV_VAR, "").strip().lower() in _TRUTHY_ENV_VALUES
