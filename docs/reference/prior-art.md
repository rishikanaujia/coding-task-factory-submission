# Prior art

Existing work this project builds on. The first three were named by the organisers; the rest came from a web search on 28 November 2026. Figures are as reported by each project and were taken from search summaries, not from reading the papers in full.

## Benchmarks named by the organisers

| Benchmark | What it is |
|---|---|
| SWE-bench (Princeton, 2023) | Real GitHub issues from open-source Python repositories; a model must produce a fix that makes the issue's tests pass |
| SWE-bench Verified (2024, with OpenAI) | A 500-task subset of SWE-bench checked by human engineers to remove unclear or unsolvable tasks |
| LiveCodeBench (UC Berkeley and others) | Continuously collects new problems so models cannot have seen them in training |

## Pipelines that generate or collect tasks

| Project | Input | How tasks are made | Scale reported |
|---|---|---|---|
| [SWE-smith](https://github.com/SWE-bench/SWE-smith) ([paper](https://arxiv.org/abs/2504.21798)) | Python repository | Builds a container, then creates tasks that break existing tests: model-written bugs, rule-based bug injection, combined bugs, reversed pull requests | 50,000 tasks from 128 repositories |
| [SWE-bench-Live](https://www.microsoft.com/en-us/research/publication/swe-bench-goes-live/) with [RepoLaunch](https://arxiv.org/pdf/2603.05026) | GitHub repositories | Mines real issues; RepoLaunch is an agent that installs and builds each repository automatically | 1,319 tasks from 93 repositories; about 70% build success across nine languages |
| [SWE-rebench V2](https://arxiv.org/html/2602.23866v1) | GitHub repositories | Mines pull requests, builds containers, extracts tests that fail before and pass after | 32,000+ tasks, 20 languages, 3,600+ repositories |
| [SWE-Bench++](https://arxiv.org/abs/2512.17419v1) | GitHub pull requests | Four stages: sourcing, environment build, test extraction, quality checks | Not noted |
| [codeprobe](https://github.com/sjarmak/codeprobe) | Your own private repository | Mines merged pull requests into tasks, runs coding agents on them and ranks the results | Tool, not a dataset |

## Commercial market

Selling coding tasks and test environments to AI labs is an established business. One analysis counted more than 35 companies, mostly working under closed contracts with labs ([SemiAnalysis](https://newsletter.semianalysis.com/p/rl-environments-and-rl-for-science), [TechCrunch](https://techcrunch.com/2025/09/16/silicon-valley-bets-big-on-environments-to-train-ai-agents/), [Wing VC](https://www.wing.vc/content/rl-environments-for-agentic-ai-who-will-win-the-training-verification-layer-by-2030)).

## What to take from it

- **Shared core:** automatic environment setup, and the test that fails before the change and passes after it.
- **Hardest part:** getting an arbitrary repository to install and run its tests. Expect a share of repositories to fail here.
- **Known weakness of generated tasks:** they tend to be cleaner and more self-contained than real engineering work.

## Where this project differs

- Most existing pipelines mine real history or inject bugs. This one also **generates new feature requirements**, with a reference implementation and new tests, which is what the hackathon brief asks for.
- Validation goes beyond fail-before and pass-after: a blind solve from the instruction alone and a partial-patch check (see [DESIGN.md](../DESIGN.md#validation-checks)).
- Variation is planned and measured per run, not left to chance.
