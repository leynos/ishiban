Feature: Open an execution plan from the task menu
  Scenario Outline: Pick a plan by whole task number
    Given a repository with a task branch and plans on main
    When the operator looks up the plan for "<number>"
    Then the matching plan comes from "<branch>"

    Examples:
      | number | branch        |
      | 1.2.3  | 1-2-3-deliver |
      | 1.2.4  | main          |
      | 1.2.5  | absent        |
