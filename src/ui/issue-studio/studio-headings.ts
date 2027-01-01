/** @file Capability headings for the two prompt Studio pages, rendered by `PageHeading`. */

/** Heading for the Issue → Prompt page; it describes the copy-only boundary. */
export const ISSUE_HEADING = {
  eyebrow: 'Capability 01 / Issue intake & prompt drafting',
  title: 'GitHub Issue → Prompt Studio.',
  description:
    'Turn a GitHub issue into an editable agent prompt and a reviewed lody session create command. Ishiban never runs it.',
  edition: {access: 'READ', source: 'GitHub issues via the App', boundary: 'Copy-only · commands are never run'}
};

/** Heading for the Roadmap → Prompt page; checkboxes mirror the source roadmap. */
export const ROADMAP_HEADING = {
  eyebrow: 'Capability 02 / GIST roadmap intelligence',
  title: 'GIST Roadmap Viewer.',
  description:
    'Explore phases, steps and tasks. Trace prerequisites, check Lody sessions and draft a prompt from any task.',
  edition: {
    access: 'PARSER',
    source: 'mapsplice export --format json',
    boundary: 'Checkboxes reflect roadmap progress · read-only'
  }
};
