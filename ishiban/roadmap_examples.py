"""Ship the starter templates and the example project profile.

``BUILTINS`` maps each template name to its source. ``roadmap_bank`` lays the
operator's templates over it and refuses to replace a built-in. ``PROFILES``
maps a repository to the profile it has before its first save. Both are
adapted from the supplied Statelet vault documents and hold no code.
"""

_STATELET = (
    "---\n"
    'project_name: "statelet"\n'
    'project_type: "library"\n'
    'template: "Roadmap Prompts/Statelet/ExecPlan Prompt.md"\n'
    'roadmap_path: "docs/roadmap.md"\n'
    'execplan_dir: "docs/execplans"\n'
    'test_profile: "rust"\n'
    'project_focus: "Keep conventions-only use cases, public state '
    "contracts and examples aligned. Prefer small executable and "
    'behavioural fixtures over abstraction growth."\n'
    'skills: ["codegraph-mcp","kani","rust-router","verus"]\n'
    'references: ["docs/complexity-antipatterns-and-refactoring-strategies.'
    'md","docs/design.md","docs/developers-guide.md","docs/reliable-testing'
    '-in-rust-via-dependency-injection.md","docs/rstest-bdd-users-guide.md"'
    ',"docs/rust-doctest-dry-guide.md","docs/rust-testing-with-rstest-fixtu'
    'res.md","docs/users-guide.md"]\n'
    'gates: ["make check-fmt","make lint","make test"]\n'
    'research_skill: "firecrawl-mcp"\n'
    'lody_owner: "leynos"\n'
    'formal_verification: "verus"\n'
    "---\n"
    "\n"
    "# Statelet\n"
    "\n"
    "Project settings for Roadmap Prompt. The selected roadmap task "
    "supplies the branch, task number and excerpt; the template supplies "
    "the planning workflow.\n"
    "\n"
    "**Source prompts**\n"
    "- [[Codex/Statelet Task|Statelet Task]]\n"
)

_EXECPLAN = (
    "{# Shared ExecPlan workflow. Project settings belong in the profile. #}\n"
    "Work in the {{ project_name }} repository. Confirm the selected task, "
    "current branch and base before changing anything. Use `{{ branch }}` "
    "for this work; set tracking to `origin/{{ branch }}` when that ref "
    "exists. Do not rename an unrelated branch or rewrite shared history.\n"
    "\n"
    "{% if lody_owner %}\n"
    "Use `lody session rename --title {{ ('Plan: ' ~ task.title ~ ' (' ~ "
    "task.number ~ ')') | shq }}` to set the Lody session title.\n"
    "\n"
    "{% endif %}\n"
    "{% if skills %}\n"
    "Load the {{ skills | prefix('$') | code | sentence_join }} skills. If "
    "one is unavailable, record the fallback rather than assuming it ran.\n"
    "Use only `codegraph-mcp` for codebase exploration. If it is "
    "unavailable, report that limitation.\n"
    "\n"
    "{% endif %}\n"
    "Per `{{ roadmap.path | default(roadmap_path) | "
    "default('docs/roadmap.md') }}`, please formulate an execution plan "
    "using the execplans skill for the implementation tasks below, writing "
    "the plan to `{{ execplan_dir | default('docs/execplans') }}/{{ branch "
    "}}.md`.\n"
    "\n"
    "Use a Wyvern agent team to assist with the planning activity, and a "
    "community-of-experts agent team to review and revise the design before"
    " delivery.{% if research_skill %} Use `${{ research_skill }}` to "
    "resolve gaps in information about open-source tooling, common "
    "protocols or formats, or relevant prior art.{% endif %}\n"
    "\n"
    "Create or update the ExecPlan only. Reconcile stale task status, "
    "dependencies, deferrals and design decisions against the current tree."
    " State what is out of scope, what the owner alone must decide or run, "
    "milestone acceptance evidence, and rollback or recovery where "
    "relevant. Stop for explicit approval before implementation. Do not "
    "treat a checked or superseded task as permission to repeat it.\n"
    "\n"
    "{{ roadmap_excerpt }}\n"
    "\n"
    "{% if project_focus %}\n"
    "## Project-specific constraints\n"
    "\n"
    "{{ project_focus }}\n"
    "\n"
    "{% endif %}\n"
    "\n"
    "{% if formal_verification %}\n"
    "## Verification and proof planning\n"
    "\n"
    "The execplan must identify the behavioural contracts, invariants, and "
    "proof obligations introduced or affected by this work before proposing"
    " their implementation.\n"
    "\n"
    "Where a requirement introduces contractual business logic or an "
    "invariant suitable for formal verification, take a proof-sketch-first "
    "approach:\n"
    "\n"
    "1. Define the abstract model or specification independently of "
    "implementation details where practical.\n"
    "2. State the important preconditions, postconditions, invariants, and "
    "representation relationships.\n"
    "3. Sketch the major semantic lemmas required to establish correctness "
    "before designing the executable implementation around them.\n"
    "4. Use those specifications and lemma statements to pressure-test the "
    "proposed API and internal design before implementation.\n"
    "5. Defer solver-specific proof plumbing, auxiliary induction lemmas, "
    "trigger management, collection-algebra helpers, and other "
    "proof-engineering details until implementation exposes the actual "
    "verification conditions.\n"
    "\n"
    "The proof sketch should describe what must be shown, rather than "
    "prematurely committing to a particular proof decomposition. Treat "
    "proposed lemmas as hypotheses about the eventual proof structure: "
    "implementation and verification may show that some are unnecessary, "
    "require refinement, or need decomposition into smaller supporting "
    "results.\n"
    "\n"
    "Do not introduce `assume`, `admit`, trusted/external proof bodies, or "
    "equivalent shortcuts merely to make speculative proof scaffolding "
    "compile. Unproved theorem statements may remain in the execplan or "
    "design documentation until implementation reaches the relevant proof "
    "milestone.\n"
    "\n"
    "For any introduced lemmas or contractual business logic selected for "
    "formal verification, use `{{ formal_verification }}` to provide a "
    "substantive, rigorous, and well-founded exhaustive proof. A proof must"
    " establish the property from appropriate premises and must not merely "
    "restate or assume the property it claims to demonstrate.\n"
    "\n"
    "Use formal verification selectively. Diagnostics formatting, "
    "straightforward control flow, and integration plumbing should not "
    "acquire artificial proof obligations merely to satisfy this process. "
    "The execplan should explicitly state where Verus is warranted and "
    "where conventional tests or other verification techniques provide the "
    "appropriate level of assurance.\n"
    "\n"
    "{% endif %}\n"
    "## Test strategy\n"
    "\n"
    "Name exact commands, expected results, fixtures and failure cases per "
    "milestone. Separate proof, host-only or human-only checks from "
    "ordinary repository gates. Use the current repository conventions.\n"
    "\n"
    "{% if test_profile == 'rust' or test_profile == 'hybrid' %}\n"
    "Ensure that the new feature is validated with unit tests using "
    "`rstest` and behavioural tests using `rstest-bdd` where applicable, "
    "covering happy paths, unhappy paths, and relevant edge cases.\n"
    "\n"
    "Use `googletest` assertions and `pretty_assertions` for clear test "
    "semantics. These are authorized dependencies, and `googletest` is "
    "documented as working with `rstest`.\n"
    "\n"
    "Provide snapshot tests using `insta` where consistency across "
    "multivariant output formats is relevant to the requirements.\n"
    "\n"
    "Add end-to-end tests where the change affects externally observable "
    "workflows, integration contracts, persistence, command-line behaviour,"
    " network boundaries, UI flows, or other system-level behaviour.\n"
    "\n"
    "Use property tests with `proptest` or bounded model checking with "
    "`kani` when the change introduces an invariant over a range of inputs,"
    " states, orderings, or transitions. Use your best judgement to select "
    "the appropriate level of rigour.\n"
    "{% elif test_profile == 'python' %}\n"
    "Use the repository\u2019s pytest conventions and controlled fixtures. Cover"
    " typing, boundary and failure contracts; add a real integration or "
    "packaging exercise when the observable result depends on it. Keep "
    "optional dependencies and network use deliberate.\n"
    "{% elif test_profile == 'typescript' or test_profile == 'web' or "
    "test_profile == 'rescript' %}\n"
    "Test the affected schema, runtime and public contracts using the "
    "repository\u2019s JavaScript or ReScript toolchain. For UI or site "
    "behaviour use targeted browser checks, including negative, "
    "accessibility and responsive cases as relevant. Validate typechecking "
    "and the production build where affected.\n"
    "{% elif test_profile == 'ansible' %}\n"
    "Use syntax and lint checks, isolated role tests, idempotence and check"
    " mode where meaningful. State live operator steps as a separate "
    "handoff; do not run them as planning evidence.\n"
    "{% else %}\n"
    "Use the repository\u2019s actual language and runtime test tools. Include "
    "happy, unhappy, edge and consumer-visible cases as appropriate, with "
    "deterministic records where practical.\n"
    "{% endif %}\n"
    "{% if test_profile == 'hybrid' %}\n"
    "At language or workflow boundaries, test both sides and at least one "
    "representative consumer path. Use each runtime\u2019s native test tools.\n"
    "{% endif %}\n"
    "\n"
    "{% if formal_verification %}\n"
    "Where formal verification is appropriate, the execplan should make the"
    " relationship between proof and testing explicit. Tests should "
    "continue to cover executable integration and externally observable "
    "behaviour even when Verus establishes underlying semantic properties.\n"
    "\n"
    "{% endif %}\n"
    "## Documentation\n"
    "\n"
    "Record design decisions in the design document or, where substantive, "
    "in an ADR following the documentation style guide and referenced from "
    "the design document.\n"
    "\n"
    "Ensure that `docs/users-guide.md` is updated for any behavioural or {%"
    " if project_type == 'application' %}user experience change that "
    "application users should know about{% else %}public-API change that "
    "consumers of the library should know about{% endif %}.\n"
    "\n"
    "Ensure that internally facing interfaces or practices are documented "
    "in the relevant component architecture document.\n"
    "\n"
    "Ensure that internally facing conventions or practices are documented "
    "in `docs/developers-guide.md`. For new shared abstractions or utility "
    "libraries, ensure a re-use strategy is documented.\n"
    "\n"
    "{% if formal_verification %}\n"
    "Where proof obligations influence the architecture, API, "
    "representation, or invariants of the implementation, capture those "
    "decisions in the appropriate design documentation rather than leaving "
    "the proof structure as knowledge encoded only in Verus source.\n"
    "\n"
    "{% endif %}\n"
    "{% if references %}\n"
    "## Required references\n"
    "\n"
    "See:\n"
    "\n"
    "{% for ref in references %}\n"
    "- `{{ ref }}`\n"
    "{% endfor %}\n"
    "\n"
    "{% endif %}\n"
    "Ensure that the execplan signposts relevant documentation and skills.\n"
    "\n"
    "## Development discipline\n"
    "\n"
    "{% if gates %}\n"
    "Include {{ gates | code | sentence_join }} as milestone gates where "
    "they apply, verifying their current names and scope in the repository."
    "\n"
    "{% else %}\n"
    "Discover the repository\u2019s current formatter, lint, typecheck and test "
    "gates; record their exact names and when each must pass.\n"
    "{% endif %}\n"
    "\n"
    "{% if formal_verification %}\n"
    "Where the execplan includes a Verus proof milestone, include the "
    "relevant Verus verification command or project-standard proof check as"
    " an explicit milestone acceptance criterion in addition to the "
    "ordinary formatting, linting, and test gates.\n"
    "\n"
    "{% endif %}\n"
    "Keep the planning diff scoped and reversible. The implementation plan "
    "should describe reviewable checkpoints and how to collect evidence "
    "without hiding exit codes.\n"
    "\n"
    "When the planning workflow permits, publish the planning branch and "
    "open or update a draft PR for the ExecPlan, not the implementation. If"
    " a human must approve or run a command, give the exact action and "
    "expected result before stopping.\n"
    "\n"
    "Include the roadmap item number as `({{ task.number }})` in the PR "
    "title and prefix the title with `Plan:`.\n"
    "\n"
    "Link to the execplan document in the PR summary using a branch-wise "
    "link.\n"
    "\n"
    "{% if lody_owner %}\n"
    "If `LODY_SESSION_ID` is present, add `https://lody.ai/{{ lody_owner "
    "}}/sessions/${LODY_SESSION_ID}` under `## References` in the PR "
    "description. Omit the link when no session identifier is available.\n"
    "\n"
    "{% endif %}\n"
    "Leave the roadmap checkbox unchanged during planning. The implementer "
    "should mark it done only when the accepted deliverable and its "
    "evidence are complete.\n"
)

_BRIEF = """roadmap task {{ task.number }} in {{ roadmap.owner }}/{{ roadmap.repo }}.

{{ roadmap.path }}

{{ roadmap_excerpt }}

{% if references %}
Required references:
{% for ref in references %}
- {{ ref | code }}
{% endfor %}
{% endif %}
Check prerequisites and repository guidance. Report verification evidence and risks.
"""

_STEP_BRIEF = """Prepare step {{ step.number }} for {{ project_name }}.

{% if step.question %}Question: {{ step.question }}
{% endif %}
Source: {{ roadmap.path }}

{{ roadmap_excerpt }}

Task source blocks, in roadmap order:
{% for item in tasks %}
{{ item.block }}
{% endfor %}
{% if references %}
Required references:
{% for ref in references %}
- {{ ref | code }}
{% endfor %}
{% endif %}
Check the complete step and report verification evidence and risks.
"""

BUILTINS = {
    "Implement": "Implement " + _BRIEF,
    "ExecPlan Prompt": _EXECPLAN,
    "Review": "Review the implementation of " + _BRIEF,
    "Step overview": _STEP_BRIEF,
}
PROFILES = {"leynos/statelet": _STATELET}
