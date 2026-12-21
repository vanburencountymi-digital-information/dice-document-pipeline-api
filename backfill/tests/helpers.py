# Keys no reader may ever follow out of its folder or bucket, or read as two names for one file.
HOSTILE_KEYS = [
    ("parent_segments", "../../etc/passwd"),
    ("nested_parent_segment", "docs/../../secret.pdf"),
    ("absolute_path", "/etc/passwd"),
    ("empty", ""),
    ("only_dots", ".."),
    ("null_byte", "a.pdf\x00.txt"),
    ("windows_separator", "..\\..\\secret.pdf"),
    ("empty_segment", "uploads//a.pdf"),
    ("dot_segment", "./uploads/a.pdf"),
    ("trailing_slash", "uploads/"),
]
