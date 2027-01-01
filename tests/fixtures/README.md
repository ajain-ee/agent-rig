# Report fixtures (S11)

Trimmed from real captures taken during the S10 spike (`docs/s10-spike-findings.md`, run 2026-12-31).
Every file is under 200 KB. Trimming kept every test that differs between runs, every failing test,
and the first tests in id order; it removed `system-out`, `system-err`, `properties` and long failure text.
The counts in the reports therefore do not match the full suites.

| Path | Source |
|---|---|
| `go/base{1,2,3}.xml` | caddyserver/caddy `0c42171`, `gotestsum --junitfile`, three identical baseline runs (`out/go/base*.xml`). The `TestFileMatcherRootRelative<random>` id changes every run; `caddytest/integration` tests flip. |
| `go/broken.xml` | same repo, a compile break in one package: a synthetic `TestMain` failure with body `[build failed]` (`out/go/broken.xml`, untrimmed). |
| `go/default_idle_{1,2,3}.xml` | same repo, default cross-package parallelism, idle machine (`out/flake/default-idle-*.xml`). |
| `go/p1_idle_{1,2,3}.xml` | same repo, `go test -p 1`, idle machine (`out/flake/p1-idle-*.xml`). |
| `maven/run{1,2}/*.xml` | apache/commons-lang `b27fdbf`, surefire, six per-class files from two runs (`out/jvm/run*/`). |
| `gradle/*.xml` | square/okhttp `d5e2c18`, Gradle, three per-class files (`out/gradle/run1/`); `CallLimitsTest` has duplicate test ids. |
| `rust/nextest{1,2}.xml` | BurntSushi/ripgrep, `cargo nextest` junit, two runs (`out/rust/junit*.xml`); tests flip between the runs. |
| `pytest/` | see `pytest/README.md`. |
