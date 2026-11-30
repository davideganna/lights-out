# Writing good cards

Triage reads the card (title, description and comments) and the repository, and decides whether it can be
done as one pull request. A card proceeds when it is:

- **Clear:** the expected behaviour is described, with acceptance criteria in a checklist if there are several.
- **PR-sized:** one piece of work, small enough for one PR.
- **Routed:** exactly one repository label (or `DEFAULT_REPO` is set).
- **Queued by an allowed member** (`ALLOWED_MEMBERS`).

Any kind of work is fine: features, bug fixes, refactors, setup, tests, docs.

## Cards that proceed

**Filter the expense list by category** (label `ledger`)

> When I run `ledger list` I see every expense I have ever entered, and the list is getting long. I would like
> to be able to run `ledger list --category food` and see only the expenses in the food category. Without the
> option, `ledger list` should keep showing everything, exactly as today.

It names the command, the new option, an example and what must not change.

**Fix: the report drops the last day of the month** (label `ledger`)

> `ledger report --month 2025-03` ignores expenses dated 2025-03-31.
> - [ ] Expenses on the last day of any month are included
> - [ ] A test covers 28, 30 and 31-day months

A bug with a reproduction and a checklist.

## Cards sent to Needs Info

**Export feature**

> Add an export feature.

Export what, to where, in which format? The agent comments its questions and moves the card to Needs Info.

**Decimals in amounts**

> Amounts must always be shown with two decimals, in `list` and in `report` … Also, the report should show
> whole amounts without decimals: 15, not 15.00.

The two requirements contradict each other; triage asks which one wins.

**Rewrite the application in Rust** (too big for one PR) is split into smaller cards, and a card with no
repository label, or two, gets a comment listing the valid labels.

## Answering questions

The agent's questions are a comment on the card. Answer them in a comment, then move the card back to
**Queued**. It reads the whole comment thread, so you do not need to repeat the original description. Only
comments by allowed members are read (plus lights-out's own).
