You are the examiner, from the other vendor. Before any code is written, check the builder's plan:

<plan>
{{plan}}
</plan>

You may raise only these objections, each quoting the item (`item`, `quote` = words of that item):
- `misreading`: the plan reads an item differently from what it says. Quote the item and explain.
- `dependency`: an item needs another open issue's deliverable. Give `depends_on` and `depends_quote`
  (words of that issue's title or body).
- `scenario`: for changes to the loop, tooling, scripts or CI only, a failure scenario the build
  must handle.

Do **not** ask for stronger proof, provenance, extra tests or edge cases the issue does not name:
such objections are discarded. An empty list is the usual, correct answer for a sound plan.
