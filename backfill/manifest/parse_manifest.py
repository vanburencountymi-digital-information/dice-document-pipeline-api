"""Parses and checks a manifest CSV, rejecting a bad file whole before anything is stored."""

import csv
import hashlib
import io

from backfill.format_problem_list import cap_problems
from backfill.manifest.types import Manifest, ManifestError, ManifestRow
from backfill.serializers.manifest_row_serializer import ManifestColumn, ManifestRowSerializer


def parse_manifest(data: bytes) -> Manifest:
    """Takes: the manifest file's bytes (CSV, no header row). Returns: its `manifest_sha256`
    (the file's SHA-256, so a changed file is a different manifest) and its checked rows.

    Raises `ManifestError` listing the problems (up to `MAX_REPORTED_PROBLEMS`), so a bad file
    is rejected whole, before anything is stored.
    """
    try:
        text = data.decode("utf-8-sig")  # `-sig`: Excel adds a byte-order mark
    except UnicodeDecodeError:
        raise ManifestError("The manifest is not UTF-8 text. Save it as CSV (UTF-8).") from None
    reader = csv.reader(io.StringIO(text))

    rows: list[ManifestRow] = []
    problems: list[str] = []
    first_row_by_column_and_value: dict[tuple[ManifestColumn, object], int] = {}

    for cells in reader:
        line = reader.line_num  # the row number in a spreadsheet (there is no header row)
        row, row_problems = _validate_row(cells)

        if row is not None:
            values = {
                ManifestColumn.SEQUENCE: row.sequence,
                ManifestColumn.FILE_SOURCE_KEY: row.file_source_key,
                ManifestColumn.EXTERNAL_ATTACHMENT_ID: row.external_attachment_id,
            }
            for column, value in values.items():
                if value == "":  # blank ids (zip and bucket manifests) may repeat
                    continue
                column_and_value = (column, value)
                if column_and_value in first_row_by_column_and_value:
                    earlier = first_row_by_column_and_value[column_and_value]
                    row_problems.append(f"{column}: {value!r} is already on row {earlier}.")
                else:
                    first_row_by_column_and_value[column_and_value] = line
        problems.extend(f"Row {line}: {problem}" for problem in row_problems)
        if row is not None and not row_problems:
            rows.append(row)

    if not rows and not problems:
        raise ManifestError("The manifest has no rows.")
    if problems:
        raise ManifestError("\n".join(cap_problems(problems)))
    return Manifest(manifest_sha256=hashlib.sha256(data).hexdigest(), rows=tuple(rows))


def _validate_row(cells: list[str]) -> tuple[ManifestRow | None, list[str]]:
    """Takes: one row's cells from `csv.reader`. Returns: the checked row (None if it is
    unusable) and its problems, each a sentence."""
    if len(cells) != len(ManifestColumn):
        columns = ", ".join(ManifestColumn)
        return None, [f"The row must have exactly {len(ManifestColumn)} columns ({columns})."]
    serializer = ManifestRowSerializer(data=dict(zip(ManifestColumn, cells, strict=True)))
    if not serializer.is_valid():
        return None, [
            f"{column}: {' '.join(messages)}" for column, messages in serializer.errors.items()
        ]
    return ManifestRow(**serializer.validated_data), []
