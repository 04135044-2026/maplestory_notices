"""Expand saved table spans for model inputs, leaving official blocks untouched."""


def expand_cells(rows):
    grid = [{} for _ in rows]
    for index, cells in enumerate(rows):
        column = 0
        for cell in cells:
            width = max(1, int(cell.get("colspan", 1)))
            height = max(1, int(cell.get("rowspan", 1)))
            while any(c in grid[index] for c in range(column, column + width)):
                column += 1
            text = " ".join(str(cell.get("text", "")).split())
            for row in range(index, min(len(rows), index + height)):
                for col in range(column, column + width):
                    copied = row != index or col != column
                    grid[row][col] = "〔同格〕" + text if copied and text else text
            column += width
    columns = max((max(row, default=-1) + 1 for row in grid), default=0)
    return "\n".join(
        " | ".join(row.get(col, "") for col in range(columns)) for row in grid
    )


def model_block_text(block):
    structure = block.get("structure") or block
    if "cells" in structure:
        return expand_cells(structure["cells"])
    return block.get("text", "")
