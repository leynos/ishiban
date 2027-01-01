Feature: Roadmap progress from the collector
  Scenario: Open one roadmap with other projects linked
    Given the workspace links three repositories with cached progress for the second
    When the operator opens the roadmap page
    Then only the selected roadmap is requested
    And the picker shows cached progress without scanning the other projects

  Scenario: Open a task fragment and inspect its actions
    Given a task link to the second entry with a running session
    When the operator opens a linked task menu
    Then the menu offers the source, active Lody session and matching ExecPlan
    And copying includes both preambles and only the selected task
    And copying a different task stacks two independently dismissible notifications
    And the repository filters hide and restore each status without more roadmap reads

  Scenario: Copy a roadmap entry when clipboard access is denied
    Given a task link to the second entry with a running session
    When the operator copies via the keyboard menu with clipboard access denied
    Then the menu closes and a dismissible toast reports the failed copy

  Scenario: Distinguish missing plans from lookup failures
    Given a task link to the second entry with a running session
    When a pending ExecPlan check confirms there is no plan
    Then the menu drops the pending status without a warning
    And a subsequent lookup failure shows a warning

  Scenario: Inspect an in-flight task on the dependency graph
    Given a task link to the second entry with a running session
    When the operator opens the graph task menu
    Then the menu offers the source, active Lody session and matching ExecPlan
    And copying includes both preambles and only the selected task

  Scenario: Retrace selections without leaving the roadmap
    Given a task link to the second entry with a running session
    When the operator selects another task twice and changes project
    Then Back and Forward retrace each distinct selection

  Scenario: Return to the workspace without a fragment
    Given a task link to the second entry with a running session
    When the operator visits another project and saves graph and filter choices
    Then a fresh visit restores the project and view settings
    And an explicit project link overrides the remembered project

  Scenario: Compare the impact of an in-flight task across two projects
    Given a task link to the second entry with a running session
    When the operator turns on Unlock potential
    Then the ledger shows one immediate unlock in another project
    And the graph includes later and discounted work only in the corresponding outlook
    And switching off the overlay restores the graph without fetching other projects

  Scenario: Follow a portfolio leader and return to the task on screen
    Given a task link to the second entry with a running session
    When the operator opens the project alone and follows a portfolio leader
    Then Back restores the task that was on screen

  Scenario: Keep the overlay and outlook local to a workspace
    Given a task link to the second entry with a running session
    When the operator turns on Unlock potential
    And the operator saves Ambitious and leaves the roadmap
    Then the workspace restores the enabled overlay and Ambitious outlook
    And another workspace starts with the overlay off and Immediate selected

  Scenario: Explain shared credit in the task inspector
    Given a task link to the second entry with a running session
    When the operator turns on Unlock potential
    Then the Ikarean inspector distinguishes later tasks from shared blockers

  Scenario: Follow a completed task in a Markdown-only roadmap
    Given a Markdown-only link to a completed task
    When the operator opens that roadmap
    Then the completed task is selected despite the default filter
    And selecting the open task updates the fragment
