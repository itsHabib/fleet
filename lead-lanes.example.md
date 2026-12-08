# Lane Ownership Registry (Example)
#
# Copy to `lead-lanes.md` to declare folders or repo subpaths currently owned by an
# interactive lead session so dispatched `door` and `gpt-door` workers defer (`for_cc`)
# instead of colliding on shared branches.
#
# Format: one `path | owner & note` per line (Markdown tables are also accepted).
# A path may be absolute/home-relative (`~/dev/repo`) or `<repo-name>:<subpath>`.

~/dev/core-api | Claude Lead — API schema & migrations
~/dev/web-client | Codex Lead — Frontend & Playwright E2E
ml-bench:benchmarks/live | Antigravity Lead — Live evaluation harness
