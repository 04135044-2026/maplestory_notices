"""Conservative, offline reward-table extraction from structured cells."""

import re

RULE = "reward-table-v1"
NAME = re.compile("獎勵|道具|物品")
QUANTITY = re.compile("(?:獎勵|道具|物品)?(?:數量|個數)")
PLACEHOLDERS = {"", "-", "－", "—", "無"}


class UnsupportedTable(ValueError):
    pass


def _tree_cells(parts):
    rows, tables = [], []

    def text(node):
        if isinstance(node, str):
            return node
        if not isinstance(node, dict):
            raise UnsupportedTable("invalid_structure")
        if "image" in node or node.get("tag") == "img":
            raise UnsupportedTable("image_cell")
        if node.get("tag") == "table":
            tables.append(node)
        children = node.get("children", [])
        value = "\n" if node.get("tag") == "br" else "".join(map(text, children))
        if node.get("tag") == "tr":
            cells = []
            for child in children:
                if isinstance(child, dict) and child.get("tag") in {"td", "th"}:
                    cells.append(
                        {
                            "text": text(child),
                            "colspan": child.get("colspan", 1) or 1,
                            "rowspan": child.get("rowspan", 1) or 1,
                        }
                    )
            rows.append(cells)
        return value

    for part in parts:
        text(part)
    if len(tables) != 1:
        raise UnsupportedTable("nested_or_missing_table")
    return rows


def _grid(cells):
    if not isinstance(cells, list) or not 2 <= len(cells) <= 10000:
        raise UnsupportedTable("missing_rows")
    grid = [dict() for _ in cells]
    spans = []
    for r, row in enumerate(cells):
        if not isinstance(row, list):
            raise UnsupportedTable("invalid_row")
        column = 0
        for cell in row:
            if not isinstance(cell, dict) or not isinstance(cell.get("text"), str):
                raise UnsupportedTable("invalid_cell")
            if cell.get("images") or cell.get("nested_table"):
                raise UnsupportedTable("image_or_nested_table")
            while column in grid[r]:
                column += 1
            width, height = cell.get("colspan", 1) or 1, cell.get("rowspan", 1) or 1
            if (
                type(width) is not int
                or type(height) is not int
                or not 1 <= width <= 64
                or not 1 <= height <= len(cells) - r
                or column + width > 64
            ):
                raise UnsupportedTable("invalid_span")
            value = "\n".join(
                re.sub(r"[^\S\n]+", " ", line).strip()
                for line in cell["text"].splitlines()
            ).strip()
            for y in range(r, r + height):
                for x in range(column, column + width):
                    if x in grid[y]:
                        raise UnsupportedTable("overlapping_span")
                    grid[y][x] = value
            spans.append((r, width))
            column += width
    width = max(map(len, grid))
    if any(set(row) != set(range(width)) for row in grid):
        raise UnsupportedTable("inconsistent_columns")
    return [[row[c] for c in range(width)] for row in grid], spans


def _role(value):
    value = re.sub(r"\s", "", value)
    if QUANTITY.fullmatch(value):
        return "quantity"
    if value.endswith(("條件", "數量", "個數", "說明", "備註", "機率")):
        return "condition"
    if NAME.search(value):
        return "name"
    return "condition"


def extract_table(structure, *, safety=None, title=None):
    """Reject the entire table on any ambiguity; never parse text's pipes."""
    headings = []
    try:
        if not isinstance(structure, dict):
            raise UnsupportedTable("invalid_structure")
        if "table" in structure and safety == "missing_safety_evidence":
            safety = False
        if safety:
            raise UnsupportedTable(safety)
        if structure.get("images") or structure.get("image"):
            raise UnsupportedTable("image_cell")
        if "table" in structure:
            cells = _tree_cells(structure["table"])
        else:
            # Historical review cells have no nested-table/image flags. Require
            # a matching saved-HTML safety check rather than assuming safety.
            if safety is None:
                raise UnsupportedTable("missing_safety_evidence")
            if safety:
                raise UnsupportedTable(safety)
            cells = structure.get("cells")
        grid, spans = _grid(cells)
        header_count, roles = None, None
        headings = grid[0]
        for count in range(1, min(4, len(grid) - 1) + 1):
            if count > 1 and not any(
                r == count - 2 and width > 1 for r, width in spans
            ):
                # Only merged header rows justify looking past the first row.
                # A reward-like value in a data row is never a header.
                break
            combined = [
                next((grid[r][c] for r in range(count - 1, -1, -1) if grid[r][c]), "")
                for c in range(len(grid[0]))
            ]
            candidate = [_role(value) for value in combined]
            for column in range(1, len(candidate)):
                if candidate[column - 1] == "name" and re.search(
                    "數量|個數", combined[column]
                ):
                    candidate[column] = "quantity"
            # A merged title above the real headers is not a reward column.
            if "name" in candidate and not any(
                width > 1 and r == count - 1 for r, width in spans
            ):
                header_count, roles, headings = count, candidate, combined
                break
        if header_count is None:
            raise UnsupportedTable("ambiguous_header")
        if any(r >= header_count and width > 1 for r, width in spans):
            raise UnsupportedTable("merged_data_columns")
        names = [c for c, role in enumerate(roles) if role == "name"]
        quantities = {
            c: c + 1 if c + 1 < len(roles) and roles[c + 1] == "quantity" else None
            for c in names
        }
        if {c for c, role in enumerate(roles) if role == "quantity"} != {
            c for c in quantities.values() if c is not None
        }:
            raise UnsupportedTable("ambiguous_quantity_pairing")
        result = []
        skipped_placeholder_cells = 0
        for index, row in enumerate(grid[header_count:], header_count):
            if row == headings:
                continue
            for column in names:
                name = row[column]
                quantity = quantities[column]
                quantity_value = row[quantity] if quantity is not None else ""
                if name in PLACEHOLDERS:
                    if quantity_value not in PLACEHOLDERS:
                        raise UnsupportedTable("ambiguous_reward_name")
                    skipped_placeholder_cells += 1
                    continue
                names_in_cell = name.splitlines()
                if len(names_in_cell) > 1:
                    if not quantity_value:
                        quantities_in_cell = [""] * len(names_in_cell)
                    else:
                        quantities_in_cell = quantity_value.splitlines()
                        if len(quantities_in_cell) != len(names_in_cell):
                            raise UnsupportedTable("ambiguous_reward_quantity")
                else:
                    quantities_in_cell = [quantity_value]
                for line, (name, amount) in enumerate(
                    zip(names_in_cell, quantities_in_cell, strict=True)
                ):
                    if name in PLACEHOLDERS:
                        if amount not in PLACEHOLDERS:
                            raise UnsupportedTable("ambiguous_reward_name")
                        continue
                    if name == headings[column]:
                        raise UnsupportedTable("ambiguous_reward_name")
                    item = {
                        "name": name,
                        "quantity": amount or None,
                        "condition": " · ".join(
                            f"{heading}：{value}"
                            for heading, value, role in zip(
                                headings, row, roles, strict=True
                            )
                            if role == "condition" and value
                        )
                        or None,
                        "group_name": headings[column]
                        if len(names) > 1
                        else title or headings[column],
                        "row": index,
                        "column": column,
                    }
                    if len(names_in_cell) > 1:
                        item["line"] = line
                    result.append(item)
        if not result:
            raise UnsupportedTable("no_reward_rows")
        return {
            "rows": result,
            "reason": None,
            "headings": headings,
            "skipped_placeholder_cells": skipped_placeholder_cells,
        }
    except (UnsupportedTable, TypeError, KeyError) as exc:
        return {
            "rows": [],
            "reason": str(exc)
            if isinstance(exc, UnsupportedTable)
            else "invalid_structure",
            "headings": headings,
            "skipped_placeholder_cells": 0,
        }
