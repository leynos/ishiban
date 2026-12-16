Feature: Roadmap progress from the collector
  Scenario: Open one roadmap with other projects linked
    Given the workspace links three repositories with cached progress for the second
    When the operator opens the roadmap page
    Then only the selected roadmap is requested
    And the picker shows cached progress without scanning the other projects
