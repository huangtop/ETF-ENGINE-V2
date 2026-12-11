import io

import pytest
import openpyxl

from etf_engine.providers.official_files import (
    read_xlsx_rows,
)


def test_valid_xlsx():
    workbook = openpyxl.Workbook()
    workbook.active.append(["Name", "Weight"])
    workbook.active.append(["TEST", 1.0])

    buffer = io.BytesIO()
    workbook.save(buffer)
    workbook.close()

    sheets = read_xlsx_rows(buffer.getvalue())
    rows = next(iter(sheets.values()))

    assert rows[0] == ("Name", "Weight")
    assert rows[1] == ("TEST", 1.0)


def test_reject_invalid_xlsx():
    with pytest.raises(ValueError):
        read_xlsx_rows(b"<html>Error</html>")
