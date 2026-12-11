"""Shared readers for official ETF holdings files."""

import csv
import io
import zipfile
import re
import math


def read_csv_rows(content):
    """Read an official CSV without guessing its schema."""
    text = content.decode("utf-8-sig")

    if text.lstrip().startswith("<"):
        raise ValueError("HTML returned instead of CSV")

    return list(csv.reader(io.StringIO(text)))


def read_xlsx_rows(content):
    """Return worksheet rows, preserving raw cell values."""
    import openpyxl

    if not zipfile.is_zipfile(io.BytesIO(content)):
        raise ValueError("Invalid XLSX response")

    workbook = openpyxl.load_workbook(
        io.BytesIO(content),
        read_only=True,
        data_only=True,
    )

    try:
        return {
            sheet.title: list(sheet.values)
            for sheet in workbook.worksheets
        }
    finally:
        workbook.close()


def canonical_header(value):
    return re.sub(
        r"[^a-z0-9]+",
        "",
        str(value or "").strip().lower(),
    )


def find_header(rows, required_groups):
    """Find a row containing all required column groups."""
    for index, row in enumerate(rows):
        headers = {
            canonical_header(value): col
            for col, value in enumerate(row)
            if value is not None
        }

        selected = {}

        for field, aliases in required_groups.items():
            column = next(
                (
                    headers[canonical_header(alias)]
                    for alias in aliases
                    if canonical_header(alias) in headers
                ),
                None,
            )

            if column is None:
                break

            selected[field] = column

        if len(selected) == len(required_groups):
            return index, selected

    raise ValueError("Required holdings columns missing")


def parse_number(value):
    """Parse numbers without inferring weight units."""
    text = str(value).strip().replace(",", "")

    if text.endswith("%"):
        text = text[:-1].strip()

    number = float(text)

    if not math.isfinite(number):
        raise ValueError("Non-finite holdings value")

    return number
