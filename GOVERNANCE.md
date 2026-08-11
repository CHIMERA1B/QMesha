# QMesha Governance

This document describes how decisions are made in the QMesha project. It is deliberately modest
about the project's current scale: QMesha is early, and pretending to have elaborate governance
structures that do not yet exist would be misleading. What follows describes how the project is run
today and how it is intended to evolve.

## Current state

QMesha is presently maintained by a single maintainer, [@CHIMERA1B](https://github.com/CHIMERA1B),
who acts as Benevolent Dictator For Now (BDFN). All decisions on technical direction, releases, and
contribution acceptance currently rest with the maintainer. This is a normal and honest starting
point for a young project, and the structure below is designed to distribute that authority as the
contributor base grows rather than to concentrate it permanently.

## Roles

**Users** are anyone running QMesha. Users influence the project by filing issues, describing use
cases, and reporting defects. No formal status is required and user reports carry real weight in
prioritization.

**Contributors** are anyone whose pull request has been merged. Contributors have no formal
obligations and may contribute as often or as rarely as they wish.

**Maintainers** hold commit access, review and merge pull requests, cut releases, and are
responsible for the project's technical coherence. Maintainers are expected to respond to review
requests in reasonable time and to act in the interest of the project rather than any single
employer or downstream user.

## Becoming a maintainer

A contributor may be invited to become a maintainer after a sustained record of quality
contributions and constructive participation in review. In practice this means several merged
non-trivial pull requests, demonstrated understanding of the architectural conventions described in
[CONTRIBUTING.md](CONTRIBUTING.md), and reliable, courteous engagement with other contributors.

Existing maintainers propose and decide on new maintainers by consensus. Once there are three or
more maintainers, the BDFN role dissolves and the project moves to consensus decision-making as
described below. This threshold is stated in advance precisely so that the transition is not
contingent on the original maintainer's willingness to give up control.

## How decisions are made

Routine changes, including bug fixes, documentation, tests, and self-contained features, are decided
through pull request review. One maintainer approval and passing continuous integration are
sufficient to merge.

Substantial changes are decided through discussion in a GitHub issue before implementation begins.
A change is substantial if it alters public API surface, changes default behavior in a way that
affects existing users, adds a significant new dependency, or modifies the policy engine's
enforcement guarantees. Opening an issue first protects contributors from investing effort in work
that will not be merged.

While the project has a single maintainer, that maintainer decides. Once the project has three or
more maintainers, decisions on substantial changes are made by consensus among maintainers, meaning
no maintainer sustains a reasoned objection. Where consensus cannot be reached, a simple majority
of maintainers decides, and the reasoning is recorded in the relevant issue so that the decision is
auditable after the fact.

## Non-negotiable design commitments

Certain properties are treated as commitments to users rather than as ordinary design choices, and
changes that would weaken them require explicit, documented justification and unanimous maintainer
agreement:

| Commitment | Rationale |
|---|---|
| The Markdown vault remains authoritative and human-readable | Users must be able to leave QMesha and keep their knowledge base intact |
| Vector and graph indices remain rebuildable from the vault | Derived state must never become a lock-in mechanism |
| Consequential and spending actions route through the policy engine | The human-on-the-loop guarantee depends on a single enforcement chokepoint |
| Tool access goes through MCP rather than provider-specific hard-coding | Interoperability is a core purpose of the project, not a feature |
| The project remains under an OSI-approved license | QMesha is intended to stay open source permanently |

## Releases

Releases follow semantic versioning. Maintainers cut releases from `main` when a meaningful set of
changes has accumulated; there is no fixed calendar. Breaking changes require a major version
increment and must be documented with a migration path.

## Changing this document

Amendments to this document follow the process for substantial changes and must be proposed through
a pull request so that the change history is public.
