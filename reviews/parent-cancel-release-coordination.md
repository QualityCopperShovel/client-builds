# Release coordination miss during parent cancellation repair

Source: [ef40 coordination](https://jessald.excessivecode.com/?session=7622a33049f6), following the [original repair request](https://jessald.excessivecode.com/?session=649098d44007&message=15365592).

Session7622 published the cancellation cleanup change aa08 to client-builds main while ef40's native validation parent was still waiting for Mac capacity. The coordination message arrived after release. The dispatch helper resolves the branch name again for fallback, but compares the child's revision to the original parent's revision.

Observed failure: [validation parent](https://github.com/QualityCopperShovel/client-builds/actions/runs/52572873559) was pinned to d23e; [fallback child](https://github.com/QualityCopperShovel/client-builds/actions/runs/52573889813) started at aa08. Both parent jobs raised `Workflow ref changed during dispatch; rerun from the current revision` at 12:22 PM EST on December 29, 2026. The wrapper cancelled the mismatched child and the parent failed. Session7622 caused this release collision; the exact-source guard behaved as designed.

Recovery was handed to active validation owner ef40 under discovered defect `client-builds-fallback-moving-main-ref`. Session7622 did not retry or cancel the validation, or change main again. The cancellation repair's separate regression and Ubuntu fixture evidence remains valid; it does not establish that this native validation succeeded.

Lesson from this case: before advancing the workflow branch used by active hosted validation parents, inspect their pinned revision and coordinate the release with the validation owner. A parent can dispatch its fallback later even after its first workers have been dispatched. Preserve the exact-source check; do not work around it by silently accepting a different revision.
