## What this changes

<!-- What it does, and why. If it fixes an issue, reference it. -->

## How it was verified

<!--
Not "tests pass" — which tests, and would they have failed before the change?

A test that cannot fail is worse than no test, because it implies coverage that
does not exist. If you added one, consider breaking the code deliberately to
confirm the test notices.
-->

## Checklist

- [ ] `make lint`, `make typecheck`, and `make test` all pass locally
- [ ] Tests added or updated, and they fail without this change
- [ ] Unit tests do not require a network or a model credential (mark live tests `@pytest.mark.integration`)
- [ ] Documentation updated if behaviour or configuration changed
- [ ] The [implementation status table](../README.md#implementation-status) updated if a module's status changed

## If this touches governance

<!--
Delete this section if it does not apply.

Changes to the policy engine, approval thresholds, or the council's aggregation
warrant more care than the rest of the codebase, because a fault there fails
silently and expensively. Please state:
-->

- What can now happen that could not happen before?
- Which check refuses the action if this change is wrong?
- Does any spend path avoid the policy engine as a result?

## Anything unresolved

<!--
Known limitations, deliberate omissions, or decisions you are unsure about.
Stating these is genuinely helpful, not a weakness in the PR.
-->
