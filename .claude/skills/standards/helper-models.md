# Helper models: which model and effort does each work item

Each work item names the helper that does it, so the choice is made once, when the item is planned, by this one
question: **if this helper makes a mistake, does the item's own check catch it?**

| Kind | Use it when | What the check shows |
|---|---|---|
| `none` | One command or one row. The session does it itself, with no helper. | The command's own output |
| `sonnet-medium` | Written steps, load files, fetches, counts, drawing pages | A number in the check shows every mistake |
| `sonnet-high` | A small code change in one place with a test, or data with many odd cases | The check shows most mistakes |
| `opus-medium` | Code over several files, things that run at the same time, live or customer data, a migration | A mistake could pass the check |
| `opus-high` | Judgement that later items stand on: instruction texts, what counts as evidence, plan and plan review, finding a cause | Often nothing: later work builds on the mistake |

When two kinds fit, take the one further down the table.

- **Write it on the item** as the line `Helper: <kind>, because <few words>` and the label `helper:<kind>`
  (`bd create ... -l helper:<kind>`, or `bd update <id> --add-label helper:<kind>`). One `helper:` label per item.
- **Start the item's helpers by the label.** A project's start hook may set model and effort from it; with no such hook,
  pass them on the Agent call. Name the item first in the prompt (`Work item: <id>`). A helper that only runs test
  commands keeps its own small model.
- **No label yet?** Answer the question and add the label before the first helper starts.
- **The check failed twice?** Go one step up: `bd update <id> --remove-label helper:<old> --add-label helper:<new>`, change
  the `Helper:` line too, and note why on the item.
- **Never weaker only to save on the longest line.** The plan's longest chain of waiting items sets its end date, and a
  redo there costs more than the stronger model.
- This is about the helpers that do the work, not about the model a product uses inside a run.
