# iPhone build runner

Use the standard macOS 15 Intel runner for iPhone TestFlight uploads.

Run 41511969406 never acquired a hosted runner. GitHub reported arm64 capacity
constraints and cancelled the job before any build step ran. The standard
macos-15-intel label uses the x64 pool and includes Xcode 26.3. The existing
workflow still checks the installed Xcode version before archiving.

Native source snapshots, signing, deadlines, upload and receipt checks stay in
the same workflow. After an unstarted run fails, dispatch the same private source
and build number with the corrected workflow; do not rerun the old runner config.
Client source and source artifacts must never be added to this public repository.

## Simulator first boot

Validation starts the simulator before its build and waits for readiness only before launching.

Run 42073228317 built the device app, then timed out during first-run migration
(LaunchServices and MCProfile), before any app or UI test could run. The passing
baseline 42070155210 used the same Intel label and iPhone 17 device. Its migration
also ran close to the deadline. This is infrastructure failure, not a UIKit result.

Preboot alone failed in run 42075758783: the seeded iPhone 17 on iOS 26.2
again timed out in LaunchServices migration. Preboot memory had no compression or
swap, and the writable disk had 108 GiB free. Compiler pressure is not a supported
explanation for this second failure.

Validation now creates one fresh iPhone 16 on installed iOS 18.6. The retained
runtime manifest confirms that runtime is available and supports the device and
both runner architectures. This isolates the seeded 26.2 migration path; it is a
repair to validate, not a proven UIKit pass. Never use known-broken 18.5 or silently
fall back when 18.6 is absent. TestFlight stays on the distribution toolchain and
is not gated on this infrastructure repair.

Run 42082067159 used the same image, runtime and device, yet LaunchServices
migration was still running at 162 seconds; in 42078029818 it ended near 77
seconds and full readiness came at 114. First-boot migration speed varies by
machine, so an idle wait at job start is fragile. `simctl boot` now returns while
migration continues during the simulator build. Readiness is then checked with
300 seconds left.

Keep the 30-second create, 60-second boot and 300-second readiness limits. Retain
selection, runtime, memory, disk and boot progress in the existing artifact so a
timeout leaves evidence even if combined GitHub logs omit the failed step. A failed boot
start or readiness wait stops later steps, and always-run upload keeps
evidence. Do not retry a failed boot within the same job.

## Job budget

Each job's cap must exceed the sum of its step deadlines, so a slow step fails with its own log.

Run 42078029818 hit the old 20-minute cap 98 seconds into UI tests. Run 42084161049
then ran `swift test` beside simulator migration: the package build alone took 446
seconds and the 600-second bound fired before tests finished. One 4-core Intel
machine was compiling three times and migrating a simulator in sequence.

Validation now runs two parallel jobs on the chosen standard runner. `core` builds
package tests (720 s), runs them (600 s, streaming with `NSUnbufferedIO=YES` and
`swift test --skip-build --verbose` so `macos-15-intel` fallback runs neither
buffer silently nor time out at 300 s) and builds the Release device app (360 s),
capped at 30 minutes. `simulator` discovers runtimes (30 s + 420 s), creates and
boots the device (30 s + 60 s), builds for testing (540 s, overlapping migration),
waits for readiness (300 s), installs (90 s + 30 s), runs UI tests (900 s) and keeps
evidence (about 170 s), capped at 45 minutes. A run passes only when both jobs pass.
When adding or lengthening a step, keep its job's sum under the cap;
`tests/test_validation_budget.py` checks that sum against each cap.

## Simulator architecture

Build simulator tests only for the runner's architecture. Pass `ONLY_ACTIVE_ARCH=YES`
and `ARCHS="$(uname -m)"` to `build-for-testing` for the chosen device.

Run 42089772549 passed core tests and the device build but hit the 540-second
simulator build limit. Its log shows Swift dependency builds and app linking for
both arm64 and x86_64, even though the runner is Intel. The generated project
defaults include both; the chosen simulator does not need both binaries.
The workflow now restricts this validation build to the host chip. Device and
TestFlight builds keep their own settings. Step and job deadlines stay the same.

## Simulator discovery

Run 42092304293 timed out during the first `xcrun simctl list runtimes -j`
after 30 seconds, before device creation or compilation.

The retained JSON was empty. No CoreSimulator logs or resource samples were captured because the old
evidence step required a device ID. This does not establish why startup stalled
and does not test the host-only build change. Core tests and the device build passed.

Discovery now has its own step: tool lookup has 30 seconds and one cold-start
runtime query has 120 seconds. There is no retry or fallback runtime. These
bounds fit within the existing 35-minute simulator job cap. The longer first
query accommodates service startup; it is not a proven fix for the old timeout.
Start/end elapsed time, phase and status, stderr, memory and disk samples are
retained. Any failed simulator job also captures process state and up to 200
CoreSimulator service log lines, even before a device exists. These logs can
distinguish tool lookup failure from a stalled service query on the next run.

Runs [49035010004](https://github.com/QualityCopperShovel/client-builds/actions/runs/49035010004)
(2026-12-12) and [49953024184](https://github.com/QualityCopperShovel/client-builds/actions/runs/49953024184)
(2026-12-17) both hit that 120-second query bound on the standard macos-15 image
with Xcode 26.3. The retained process state names the cause: `simdiskimaged` was
still running at 90-97% CPU, and the disk sample taken after the deadline showed
the runtime volumes it mounts under `/Library/Developer/CoreSimulator/Volumes`
appearing during the query, 14 of 23 after 120 seconds in the first run and all
23 just past 120 seconds in the second. The image carries 16 runtimes (iOS, tvOS,
watchOS and visionOS) as separate disk images, and the first CoreSimulator query
answers only once every one is mounted. Earlier runs on the same image answered
in 4 and 30 seconds, so some machines start with the volumes already mounted.
This is runner image startup work, not a source or tooling fault.

The cold-start query bound is now 420 seconds: twice the slowest measured rate
(23 volumes at 8.6 seconds each), with the 30-second tool lookup, single attempt,
fixed iOS 18.6 runtime and retained evidence unchanged. The simulator job cap rises
from 35 to 45 minutes so that it still exceeds the summed step deadlines. This
accommodates the measured mount time; it does not shorten it.

## Simulator app startup

Install and launch are separate traced phases with 90-second and 60-second limits. Neither retries in the same job; the existing 35-minute cap still exceeds the summed step limits.

Validation 42401402861 attempts 1 and 2 timed out in a combined install/launch step. Simulator logs reported the app installed after about 15 seconds, but no launch result was saved. This does not prove which call stalled or an app crash. Phase start/terminal elapsed time and exit status now close that gap. Wider cold-start bounds allow the next call to finish or fail by name; they do not establish the old cause.

Startup failure evidence includes installcoordinationd and installd for this bundle. The artifact name includes the run attempt: two old attempt artifacts had the same name, and downloading by run returned the first one's files. Preserve exact attempt identity when reviewing a rerun.

## One launch owner

Source: https://github.com/QualityCopperShovel/client-builds/actions/runs/42490209952 (2026-11-08).

The merged 0.35.1 source passed core tests and both device and simulator compilation. The independent simctl launch preflight timed out after 60 seconds before XCTest ran. The retained screenshot shows the Home Screen and launch events show installation; no app launch or crash is established. Its deeper stall cause remains unknown.

Drop the duplicate simctl launch preflight. XCTest remains the one launch owner: the existing fresh-install case launches the app and requires the live web UI to render, and later cases launch it again for interaction checks. Keep the 600-second test owner and 180-second case limit, failure evidence and source-pinned artifact. Record XCTest start, terminal status and elapsed time in the existing startup evidence. This retains the behavior check while removing a second launch path that can block it.


## Interactive simulator startup

Interactive sessions bound and trace boot readiness, install, permissions and launch before handing control to the agent. Native compilation is separate evidence.

Run https://github.com/QualityCopperShovel/client-builds/actions/runs/42724593352 compiled the exact native candidate and saved its app cache, then spent about 22 minutes in the combined Install and open step before owner cancellation. No substep markers were saved. Boot readiness and install had wrappers; both privacy calls and launch were unbounded. The exact stalled call and CoreSimulator cause remain unknown.

The same run's retained relay artifact says exit reason=idle before handoff. This does not explain the simctl stall. The relay's idle clock started during build preparation and could expire before an agent received control. With a workflow-owned handoff marker, the existing watchdog begins idle expiry only after the handoff artifact is uploaded. The original absolute DEADLINE remains active throughout preparation; it is never reset or enlarged. Relays without the marker retain their old behavior.

Interactive startup now gives the five existing commands fixed labels and per-call limits (300, 90, 20, 20 and 60 seconds), sharing one 420-second monotonic deadline. A stalled permission call stops startup; non-timeout permission errors retain their prior optional behavior. The existing timeout helper saves running and terminal status, elapsed time and exit code in startup.jsonl without arguments, paths, environment or content. Boot progress and startup metadata join the existing always-uploaded session evidence. This names the failed boundary on the next authorized run; it does not prove the old stall is repaired.

The app cache key, source snapshot SHA, runtime selection, job cap and requested session lifetime are unchanged. A future authorized check can reuse the built app. This repair itself dispatches no build and does not upload to TestFlight.


## Simulator request deadlines

The relay and its client share one request budget, including queue wait, AXe recovery and response margin. A slow UI read must end by name before its caller gives up.

Run https://github.com/QualityCopperShovel/client-builds/actions/runs/42729960812 restored the exact built app, completed all startup stages and handed off. The fixture launch took about 10 seconds. The driver stopped waiting for /ui after 30 seconds; the relay logged a bridge restart and returned HTTP 502 after about 35 seconds. The artifact does not retain that exception, so the deeper AXe failure remains unknown. The old recovery allowed a 60-second command, a 20-second bridge stop, and up to five more attempts without an overall request deadline.

The existing relay request owner now consumes X-Simulator-Timeout-Seconds, or bounded defaults for older clients. It reserves transport margin and caps work by the unchanged session deadline. The action lock, subprocesses and bridge recovery consume that same monotonic budget. Stop no longer waits behind an action. Fixed stage/state/request-ID metadata is retained without arguments, output or environment. Timeout replies carry HTTP 504 and a named stage; disconnected response delivery is cancelled in the log rather than relabeled as an AXe failure. The canonical simulator client propagates its existing HTTP timeout and reports structured terminal steps. Driver phase budgets must also cap each call by the remaining phase time.

Native source 1c5 and its app cache stay unchanged. This repair runs only local relay/client fixtures; it starts no hosted build and claims no WK delegate pass. The old hosted simulator was stopped by cleanup, so a later authorized check must use the saved app cache rather than pretending that session is live.

## Installer failure evidence

[Run 42734946682](https://github.com/QualityCopperShovel/client-builds/actions/runs/42734946682)
restored the pinned simulator app. Boot readiness took about 170 seconds. The
install then used its full 90-second cap and timed out. The saved artifact lacked
installer-service evidence, so the CoreSimulator cause remains unknown.

On install failure, `scripts/capture_install_failure.py` writes one
`install-failure.json` to the existing always-uploaded session evidence artifact.
It appends running and terminal `install_evidence` rows to `startup.jsonl`. The
original install exit code remains the workflow result; capture cannot turn a
failed install into success. There is no retry.

The snapshot shares at most 15 seconds across process state, memory, disk, device
installer errors and host CoreSimulator errors. Both the existing 420-second
startup deadline and absolute session deadline cap that allowance. An exhausted
budget launches no commands and still saves terminal metadata. Each subprocess
has a smaller cap; timeout kills its process group. Input is bounded to 256 KiB
per command, with at most 100 service records and 32 process rows retained.

Only fixed service names, numeric process/resource fields, allowlisted error
domains and codes, and fixed message flags reach the artifact. Raw service
messages, paths, arguments, environment, app content and identities are omitted.
Flags describe matched error text, not a proved cause. This closes an evidence
gap; it does not claim to fix the old install stall or prove native Back behavior.

## Launch gate queue starvation

[Run 50951893304](https://github.com/QualityCopperShovel/client-builds/actions/runs/50951893304)
archived build 21897 in 142 seconds, then the upload's wait polled 15 minutes
while the native Apple Silicon launch job stayed queued without a runner. The
reusable workflow's `launch / verdict` depends on both `launch` and
`retry_runner`, so an unassigned launch stalled the verdict and blocked the
TestFlight upload. The retained job metadata shows the queued macos-15 job
with no runner_id, matching an arm64 capacity shortage. The same label did not
assign a Validate Apple client source job that cycle.

The wait step for the launch verdict now records the `launch / launch` job
status next to the verdict. After the launch job stays `queued` for more than
12 minutes the step logs a warning and exits success. This routes the upload
through the same path verdict already takes for a cancelled launch runner: the
Intel build still uploads while the arm64 pool is short. The polling cap, the
verdict job's own handling of app_check_failed, and the launch retry inside
the reusable workflow are unchanged. Native Apple Silicon validation still
runs whenever the pool returns.

Verification remains on live GitHub. The 12-minute threshold sits above the
observed queue latencies for passing TestFlight runs on 2026-12-20 and
2026-12-21 (both started within 15 seconds), and below the 30-minute cap on
the wait.

When the guard trips, the upload now records `LAUNCH_STARVED=1` in the job
environment. After the build receipt and signing-material steps complete, a
final cleanup step samples the native launch job status twice with a short
settle. When both samples still read `queued` and the upload succeeded, it
cancels the run so the fairystack-ios-testflight concurrency group releases
for the next release instead of waiting out GitHub's 24-hour pending-job
limit. A launch job that picked up a runner between the samples is left
alone: a running launch check is never cancelled.

The cleanup step scopes `actions: write` to the upload job only. It is a
best-effort cleanup (`continue-on-error: true`) so an API failure cannot
mask a successful upload. The TestFlight IPA, the build receipt artifact and
the launch-check artifact (when the native check did run) are all in place
before cancellation.

## Public relay handoff health

[Run 42739322133](https://github.com/QualityCopperShovel/client-builds/actions/runs/42739322133)
restored the cached app and completed install and launch. The final public health
check returned HTTP 530, so no handoff or native cases ran.

The earlier relay health response was 200. The saved artifact has no tunnel error body, so the
precise Cloudflare fault remains unknown. This was not an SDK compile failure.

The existing final handoff check now owns readiness; the detached early health
poller is removed. `wait_relay_health.py` reads a bounded tunnel-log tail and
excludes the provider API hostname. A 200 reply must be JSON with `ok: true` and
the exact original relay deadline. Only then is the private tunnel address saved
for encryption. Body text, addresses and tokens never enter saved metadata.

The existing 120-second address-wait allowance now includes health retries.
The original 420-second startup deadline is saved across workflow steps and caps
handoff too, as does the original absolute session deadline. Curl keeps its
five-second per-call cap. Fixed transient HTTP statuses (including 530) and
transport failures may retry after at most one second; other failures and invalid
relay replies fail immediately. Exhausted deadlines make no calls. The existing
timeout helper owns the terminal handoff state; per-attempt HTTP/exit codes and
elapsed time join `startup.jsonl` in the existing artifact. No job, runtime, build
or session bound is increased. This repair does not dispatch a hosted run.

## Hosted offline checks

The interactive simulator workflow accepts an optional `app` config key. It builds
that hosted app with its real bundle, scheme and persistent WebKit store. An empty
key preserves the main client. Build caches include the app key.

The private relay's `/location` grants that bundle location access and sets a fix.
`/network-cycle` lowers the disposable runner's default en interface, confirms an
HTTPS request fails, terminates/relaunches the app, and saves reopen/tap pictures
and accessibility trees before restoring the interface. A separate 100-second
watchdog restores it even if the relay dies. The request has a 150-second deadline.
`/saved-shot` returns either private in-memory picture; none enters public artifacts.

The optional `runtime` input keeps iOS 18.6 by default; `latest` selects the newest
installed iOS runtime. `/diagnostics` reads bounded GPU/app logs and the five most
recent WebKit crash reports, returned only through the private relay.

`/host-command` accepts an argv list and a maximum 120-second command timeout on
the disposable hosted runner. It uses the same bearer token and request deadline.
Only timing and terminal state enter public logs; arguments and output stay in the
private response. It is not a connected-computer command path.

A hosted app's initial launch failure retains its failure metadata and hands off
the installed simulator for private diagnosis. It does not establish app health.
The main client's existing launch requirement is unchanged.

The `xcode` input can select an installed toolchain before CoreSimulator starts.
Caches include toolchain/runtime. This allows a matching Xcode/iOS pair when a
new host Metal driver crashes an older simulator; empty still selects newest.

## Five-minute arm64 queue fallback

On Dec 22 run 51143121641 never acquired its arm64 launch runner; its retry
requested the same exhausted pool. Validation run 51132787277 acquired Intel
runners and passed core/device checks, with only the clipboard UI case failing.

The public validation and launch entrypoints now coordinate isolated worker
runs from Ubuntu. Each check prefers macos-15, observes runner assignment for
300 seconds from the worker creation time, and cancels an unassigned child
before dispatching the identical source inputs to macos-15-intel. Core and
simulator have separate children so an active sibling is never cancelled.
A runner observed at any sample disables fallback, including on test failure.
Assignment during cancellation fails closed. Explicit Intel input bypasses the
arm64 wait. Child links and decisions are in the parent job summaries; source
receipts and native evidence stay in the linked worker artifacts. Only these
coordinators need actions:write. TestFlight still reads launch / verdict.

Intel validation records one named exclusion in its summary and screenshots
artifact: test4ClipboardMenuPastesWithOneTap (failure 51132787277, arm64 pass
50981038198). All remaining XCTest exits are fatal and arm64 runs the full suite.
This records a platform-specific coverage gap, not a clipboard behavior pass.
The app source and uploaded 0.42.7 binary are unchanged.
