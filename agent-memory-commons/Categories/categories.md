---
type: reference
status: maintained
categories:
  - "[[categories]]"
category: categories
tags:
  - categories
description: The index of the category set. Every category is a note, so Bases views can filter on it.
---

# Categories

The index of the category set. Every category is a note, so Bases views can filter on it.

**What belongs here.** Nothing. This note is the index of the others.

**The authority** for a category is the document that governs it — the folder's own README, and the design or ops note that describes it. See Related.

Every note in this category carries this link in its `categories` property:

```yaml
categories:
  - "[[categories]]"
category: categories
```

## What is in this category

```base
filters:
  and:
    - 'file.ext == "md"'
    - 'categories.contains(link("categories"))'
properties:
  note.type:
    displayName: "Type"
  note.status:
    displayName: "Status"
views:
  - type: table
    name: "Notes in this category"
    order:
      - file.name
      - type
      - status
      - file.folder
```

## Adding a category

A category IS a note in this folder, so adding one is adding a note. Write
the note, give it a `category:` of its own name, and the value is valid the
moment the note exists: the linter reads the notes under `Categories/` as part
of the vocabulary it enforces.

The same is true of a new `type:` or a new `status:` — those are declared in
`amc-vocabulary.json` at the vault root, which the linter also reads at run
time. The vocabulary a commons enforces is the structural base plus what the
commons itself declares.

## Related

The full set, and how to add one:

- [`design`](./design.md)
- [`ops`](./ops.md)
- [`publish`](./publish.md)
- [`reference`](./reference.md)
- [`handoff`](./handoff.md)
- [`project`](./project.md)
- [`agent`](./agent.md)
- [`categories`](./categories.md) — this index.
