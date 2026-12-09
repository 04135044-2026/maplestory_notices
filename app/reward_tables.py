"""Conservative, offline reward-table extraction from structured cells."""

import re

RULE = "reward-table-v1"
NAME = re.compile("獎勵|道具|物品|內容")
QUANTITY = re.compile("數量|個數")
CONDITION = re.compile(
    "階段|條件|名次|累積|等級|排名|次數|天數|需求|達成|級別|積分|分數"
)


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
            value = cell["text"].strip()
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
    if QUANTITY.search(value):
        return "quantity"
    if CONDITION.search(value):
        return "condition"
    if NAME.search(value):
        return "name"
    return None


def extract_table(structure, *, safety=None, title=None):
    """Reject the entire table on any ambiguity; never parse text's pipes."""
    try:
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
        header_count, roles, headings = None, None, None
        for count in range(1, min(4, len(grid) - 1) + 1):
            combined = [
                next((grid[r][c] for r in range(count - 1, -1, -1) if grid[r][c]), "")
                for c in range(len(grid[0]))
            ]
            candidate = [_role(value) for value in combined]
            if (
                candidate.count("name") == 1
                and candidate.count("quantity") <= 1
                and all(candidate)
            ):
                header_count, roles, headings = count, candidate, combined
                break
        if header_count is None:
            raise UnsupportedTable("ambiguous_header")
        if any(r >= header_count and width > 1 for r, width in spans):
            raise UnsupportedTable("merged_data_columns")
        result = []
        for index, row in enumerate(grid[header_count:], header_count):
            if row == headings:
                continue
            name = row[roles.index("name")]
            if (
                not name
                or len(name.splitlines()) > 1
                or _role(name) == "name"
                and name == headings[roles.index("name")]
            ):
                raise UnsupportedTable("ambiguous_reward_name")
            result.append(
                {
                    "name": name,
                    "quantity": row[roles.index("quantity")] or None
                    if "quantity" in roles
                    else None,
                    "condition": " · ".join(
                        value
                        for value, role in zip(row, roles, strict=True)
                        if role == "condition" and value
                    )
                    or None,
                    "group_name": title or headings[roles.index("name")],
                    "row": index,
                }
            )
        if not result:
            raise UnsupportedTable("no_reward_rows")
        return {"rows": result, "reason": None, "headings": headings}
    except (UnsupportedTable, TypeError, KeyError) as exc:
        return {
            "rows": [],
            "reason": str(exc)
            if isinstance(exc, UnsupportedTable)
            else "invalid_structure",
            "headings": [],
        }
