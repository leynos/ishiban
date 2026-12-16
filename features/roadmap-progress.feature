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
    And the repository filters hide and restore each status without more roadmap reads
