"""Fixed caps for file lists and one ``read_file`` call.

The upload byte limit and the stored-text limit are settings
(``file_max_bytes``, ``file_text_max_chars``). These numbers are not.
"""

PROMPT_FILE_LIMIT = 30
TOOL_LIST_LIMIT = 50
HTTP_LIST_LIMIT = 1000
READ_DEFAULT_CHARS = 4_000
READ_MAX_CHARS = 8_000
