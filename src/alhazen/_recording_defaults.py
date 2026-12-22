"""The default tolerances of ``alhazen verify-recording``.

Here, outside ``alhazen.analysis``, so that naming them in the command's
``--help`` does not import the analysis (pandas, pyarrow): every ``alhazen``
command builds the whole parser, and the dashboard was paying a fifth of a
second for it before it could listen. ``alhazen.analysis.presentations`` and
``alhazen.analysis.verify_recording`` take them from here and explain them.
"""

DEFAULT_TOLERANCE_MS = 4.0
DEFAULT_ANCHOR_TOLERANCE_MS = 20.0
DEFAULT_PHOTODIODE_MAX_ABS_MS = 50.0
DEFAULT_MIN_WIDTH_SAMPLES = 2
