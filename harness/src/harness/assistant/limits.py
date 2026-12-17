"""Defaults for one assistant run. Tests can override them on the app factory.

The plan requires a per-group lock, a global cap of 2, a tool-round cap, a
total timeout, and at most 3 retries. It does not pick the other numbers.
Recent history is 30 messages. Older messages are folded into the summary
once more than 20 of them sit outside that window. One summary call takes at
most 40 of those messages, and one run makes at most 4 summary calls.
"""

DEFAULT_MAX_CONCURRENT = 2
DEFAULT_MAX_TOOL_ROUNDS = 8
DEFAULT_RUN_TIMEOUT_SECONDS = 60.0
MAX_MODEL_RETRIES = 3
RETRY_BACKOFF_BASE_SECONDS = 0.5
RETRY_BACKOFF_FACTOR = 2.0
RECENT_MESSAGE_LIMIT = 30
SUMMARY_BACKLOG = 20
SUMMARY_BATCH = 40
MAX_SUMMARY_ROUNDS = 4
SUMMARY_MESSAGE_CHARS = 500
OPEN_TASKS_IN_PROMPT = 30
STORED_SUMMARY_MAX = 8000
