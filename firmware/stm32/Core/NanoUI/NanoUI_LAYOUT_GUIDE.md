# NanoUI Layout Guide

This project uses a constraint-driven UI system. The key rule is:

- Build structure with `Widget`
- Size and paint with `RenderObject`
- Let `Container`, `Row`, `Column`, `ScrollColumn`, and `Button` define the page shape

## Layout Rules

1. Use `Container` as the main box.
2. Use `Row` for horizontal grouping.
3. Use `Column` for vertical grouping.
4. Use `SizedBox` for spacing.
5. Use `Spacer` for alignment and centering.
6. Use `ScrollColumn` for long content.
7. Wrap each actionable row in `Button`.

## Focus Rules

- A focusable element is usually a `Button`.
- `ScrollColumn` tracks the focused item and scrolls it into view.
- Avoid placing multiple focusable widgets inside one row.
- Prefer one row = one focus target.

## Text Rules

- Use `12` for titles and labels.
- Use `16` for important values.
- Use `24` only for very strong emphasis.
- Keep the number of font sizes small.

## Card Pattern

Recommended page row:

`Button -> Container -> Column/Row -> Text`

Recommended dashboard page:

- Title row at the top
- 2-4 card rows in the middle
- Back button at the bottom

## Sensor Page Pattern

- Main value should be larger than labels.
- Use fixed text formats when possible.
- Avoid mixing too many units on one line.
- Show only real hardware data.

## Good Example

```cpp
new Button(
    new Container(
        new Column({
            new Text("电池", 12),
            new Text(str_batt, 16)
        }),
        120, 28, 1, true, 2
    ),
    nullptr
)
```

## Bad Example

- Too many nested focusable widgets
- Unbounded width text inside small cards
- Multiple metrics crammed into one row
- Using unsupported font sizes
