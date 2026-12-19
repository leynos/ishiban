---
template: ExecPlan Prompt.md
project_type: application
execplan_dir: docs/execplans
test_profile: rust
project_focus: >-
  Keep command, daemon and plugin responsibilities separate. Check command-line
  options, configuration, localization and structured output where relevant.
skills: [hexagonal-architecture, kani, rust-router, verus, codegraph-mcp]
gates: [make check-fmt, make lint, make test]
research_skill: firecrawl-mcp
formal_verification: verus
---

# Weaver planning profile

Install this file as `projects/leynos/weaver.proj.md` in the Ishiban
configuration directory. The repository supplies its name and the roadmap
supplies the task. Leave out `references` to start from discovered documents or
save a curated list in the studio.
